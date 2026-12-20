package projectscope

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// Scope is the public metadata returned when a project is opened.
type Scope struct {
	ID            string
	ProjectID     string
	WindowID      string
	Generation    uint64
	CreatedAt     time.Time
	LastRenewedAt time.Time
	ExpiresAt     time.Time
}

type entry struct {
	scope  Scope
	ctx    context.Context
	cancel context.CancelFunc
	timer  *time.Timer
}

// Manager owns short-lived, process-local project scopes. It is intentionally
// not backed by SQLite: restarting core creates a fresh manager and therefore
// invalidates every scope issued by the previous process.
type Manager struct {
	mu          sync.Mutex
	lease       time.Duration
	now         func() time.Time
	scopes      map[string]*entry
	byWindow    map[string]string
	generations map[string]uint64
}

// NewManager creates a scope manager with the default 60 second lease.
func NewManager(lease time.Duration) *Manager {
	if lease <= 0 {
		lease = 60 * time.Second
	}
	return &Manager{
		lease:       lease,
		now:         time.Now,
		scopes:      make(map[string]*entry),
		byWindow:    make(map[string]string),
		generations: make(map[string]uint64),
	}
}

// NewManagerWithClock allows deterministic unit tests without changing the
// production lease semantics.
func NewManagerWithClock(lease time.Duration, now func() time.Time) *Manager {
	manager := NewManager(lease)
	if now != nil {
		manager.now = now
	}
	return manager
}

// Open invalidates any scope previously opened by the same window and issues a
// new opaque scope for the project.
func (m *Manager) Open(projectID, windowID string) (Scope, *status.Error) {
	if projectID == "" || windowID == "" {
		return Scope{}, status.InvalidArgument("project_id 和 window_id 不能为空")
	}
	id, err := randomID()
	if err != nil {
		return Scope{}, status.Internal("生成项目作用域失败: %v", err)
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	m.closeWindowLocked(windowID, "同窗口重新打开项目")
	now := m.now().UTC()
	m.generations[windowID]++
	ctx, cancel := context.WithCancel(context.Background())
	record := &entry{
		scope: Scope{
			ID:            id,
			ProjectID:     projectID,
			WindowID:      windowID,
			Generation:    m.generations[windowID],
			CreatedAt:     now,
			LastRenewedAt: now,
			ExpiresAt:     now.Add(m.lease),
		},
		ctx:    ctx,
		cancel: cancel,
	}
	record.timer = time.AfterFunc(m.lease, func() { m.expire(id) })
	m.scopes[id] = record
	m.byWindow[windowID] = id
	return record.scope, nil
}

// Renew extends an active scope lease.
func (m *Manager) Renew(scopeID, windowID string) (Scope, *status.Error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	record, serr := m.activeLocked(scopeID, windowID)
	if serr != nil {
		return Scope{}, serr
	}
	now := m.now().UTC()
	record.scope.LastRenewedAt = now
	record.scope.ExpiresAt = now.Add(m.lease)
	if record.timer != nil {
		record.timer.Stop()
	}
	record.timer = time.AfterFunc(m.lease, func() { m.expire(scopeID) })
	return record.scope, nil
}

// Close permanently revokes an active scope.
func (m *Manager) Close(scopeID, windowID string) (Scope, *status.Error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	record, serr := m.activeLocked(scopeID, windowID)
	if serr != nil {
		return Scope{}, serr
	}
	closed := record.scope
	m.removeLocked(record)
	return closed, nil
}

// Bind validates the scope and returns a request context that is cancelled
// when the scope closes, the project is invalidated, or the lease expires.
func (m *Manager) Bind(
	ctx context.Context, scopeID, windowID string,
) (context.Context, context.CancelFunc, Scope, *status.Error) {
	m.mu.Lock()
	record, serr := m.activeLocked(scopeID, windowID)
	if serr != nil {
		m.mu.Unlock()
		return nil, nil, Scope{}, serr
	}
	scope := record.scope
	scopeCtx := record.ctx
	m.mu.Unlock()

	bound, cancel := context.WithCancel(ctx)
	stopScope := context.AfterFunc(scopeCtx, cancel)
	cleanup := func() {
		stopScope()
		cancel()
	}
	return bound, cleanup, scope, nil
}

// InvalidateWindow revokes the active scope held by a window.
func (m *Manager) InvalidateWindow(windowID string) int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.closeWindowLocked(windowID, "窗口关闭或切换项目")
}

// InvalidateProject revokes every active scope bound to a project.
func (m *Manager) InvalidateProject(projectID string) int {
	m.mu.Lock()
	defer m.mu.Unlock()
	count := 0
	for _, record := range m.scopes {
		if record.scope.ProjectID == projectID {
			m.removeLocked(record)
			count++
		}
	}
	return count
}

// HasActiveProject reports whether at least one unexpired scope currently
// authorizes work for the project. Background dispatch uses this as a gate;
// it does not extend the scope or create a persistent authorization.
func (m *Manager) HasActiveProject(projectID string) bool {
	if projectID == "" {
		return false
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	now := m.now()
	for _, record := range m.scopes {
		if record.scope.ProjectID != projectID {
			continue
		}
		if !now.Before(record.scope.ExpiresAt) {
			m.removeLocked(record)
			continue
		}
		return true
	}
	return false
}

// ActiveScope returns the unexpired scope only when it is still bound to the
// same window and generation. Chat execution authorizations use this stricter
// liveness check so closing the initiating window always cancels the turn.
func (m *Manager) ActiveScope(scopeID, windowID string) (Scope, *status.Error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	record, serr := m.activeLocked(scopeID, windowID)
	if serr != nil {
		return Scope{}, serr
	}
	return record.scope, nil
}

// InvalidateAll revokes every scope, including scopes used by active streams.
func (m *Manager) InvalidateAll() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	count := len(m.scopes)
	for _, record := range m.scopes {
		m.removeLocked(record)
	}
	return count
}

func (m *Manager) activeLocked(scopeID, windowID string) (*entry, *status.Error) {
	if scopeID == "" || windowID == "" {
		return nil, status.ProjectScopeRequired("缺少项目作用域或窗口标识")
	}
	record, ok := m.scopes[scopeID]
	if !ok {
		return nil, status.ProjectScopeClosed("项目作用域已关闭或失效")
	}
	if record.scope.WindowID != windowID {
		return nil, status.ProjectScopeClosed("项目作用域不属于当前窗口")
	}
	if !m.now().Before(record.scope.ExpiresAt) {
		m.removeLocked(record)
		return nil, status.ProjectScopeClosed("项目作用域租约已过期")
	}
	return record, nil
}

func (m *Manager) expire(scopeID string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	record, ok := m.scopes[scopeID]
	if !ok || m.now().Before(record.scope.ExpiresAt) {
		return
	}
	m.removeLocked(record)
}

func (m *Manager) closeWindowLocked(windowID, _ string) int {
	scopeID, ok := m.byWindow[windowID]
	if !ok {
		return 0
	}
	record, ok := m.scopes[scopeID]
	if !ok {
		delete(m.byWindow, windowID)
		return 0
	}
	m.removeLocked(record)
	return 1
}

func (m *Manager) removeLocked(record *entry) {
	if record == nil {
		return
	}
	delete(m.scopes, record.scope.ID)
	if m.byWindow[record.scope.WindowID] == record.scope.ID {
		delete(m.byWindow, record.scope.WindowID)
	}
	if record.timer != nil {
		record.timer.Stop()
	}
	record.cancel()
}

func randomID() (string, error) {
	raw := make([]byte, 24)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	return hex.EncodeToString(raw), nil
}
