// Package executionauth owns process-local authorizations issued by core for
// AI callbacks, orchestration runs, and explicit MCP project bindings.
package executionauth

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"strings"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

type Kind string

const (
	KindChat        Kind = "chat"
	KindAgentRun    Kind = "agent_run"
	KindWorkflowRun Kind = "workflow_run"
)

const (
	DefaultTTL = 30 * time.Minute
	maxTTL     = 6 * time.Hour
)

type IssueRequest struct {
	Kind          Kind
	ProjectID     string
	ScopeID       string
	WindowID      string
	Generation    uint64
	SessionID     string
	RunID         string
	Caller        string
	UserMessageID string
	Capabilities  []string
	Tools         []string
}

type Authorization struct {
	Token               string
	Kind                Kind
	ProjectID           string
	ScopeID             string
	WindowID            string
	Generation          uint64
	SessionID           string
	RunID               string
	Caller              string
	UserMessageID       string
	AllowedCapabilities map[string]bool
	AllowedTools        map[string]bool
	CreatedAt           time.Time
	LastUsedAt          time.Time
	ExpiresAt           time.Time
}

func (a Authorization) AllowsCapability(id string) bool {
	return a.AllowedCapabilities[strings.TrimSpace(id)]
}

func (a Authorization) AllowsTool(name string) bool {
	return a.AllowedTools[strings.TrimSpace(name)]
}

type entry struct {
	auth       Authorization
	maxExpires time.Time
	revoked    bool
}

type Manager struct {
	mu     sync.Mutex
	ttl    time.Duration
	now    func() time.Time
	scopes *projectscope.Manager
	store  *storage.Store
	auths  map[string]*entry
}

func NewManager(
	scopes *projectscope.Manager, store *storage.Store, ttl time.Duration,
) *Manager {
	if ttl <= 0 {
		ttl = DefaultTTL
	}
	if ttl > maxTTL {
		ttl = maxTTL
	}
	return &Manager{
		ttl: ttl, now: time.Now, scopes: scopes, store: store,
		auths: make(map[string]*entry),
	}
}

func NewManagerWithClock(
	scopes *projectscope.Manager, store *storage.Store, ttl time.Duration,
	now func() time.Time,
) *Manager {
	manager := NewManager(scopes, store, ttl)
	if now != nil {
		manager.now = now
	}
	return manager
}

func (m *Manager) Issue(request IssueRequest) (Authorization, *status.Error) {
	if m == nil {
		return Authorization{}, status.Internal("执行授权管理器未接线")
	}
	projectID := strings.TrimSpace(request.ProjectID)
	if projectID == "" {
		return Authorization{}, status.ProjectScopeRequired("执行授权缺少项目归属")
	}
	switch request.Kind {
	case KindChat:
		if strings.TrimSpace(request.ScopeID) == "" ||
			strings.TrimSpace(request.WindowID) == "" ||
			strings.TrimSpace(request.SessionID) == "" {
			return Authorization{}, status.ProjectScopeRequired("对话执行授权缺少发起作用域或会话")
		}
	case KindAgentRun, KindWorkflowRun:
		if strings.TrimSpace(request.RunID) == "" {
			return Authorization{}, status.ProjectScopeRequired("运行执行授权缺少运行编号")
		}
	default:
		return Authorization{}, status.InvalidArgument("未知执行授权类型：%s", request.Kind)
	}
	token, err := randomToken()
	if err != nil {
		return Authorization{}, status.Internal("签发执行授权失败: %v", err)
	}
	now := m.now().UTC()
	auth := Authorization{
		Token: token, Kind: request.Kind, ProjectID: projectID,
		ScopeID:             strings.TrimSpace(request.ScopeID),
		WindowID:            strings.TrimSpace(request.WindowID),
		Generation:          request.Generation,
		SessionID:           strings.TrimSpace(request.SessionID),
		RunID:               strings.TrimSpace(request.RunID),
		Caller:              strings.TrimSpace(request.Caller),
		UserMessageID:       strings.TrimSpace(request.UserMessageID),
		AllowedCapabilities: stringSet(request.Capabilities),
		AllowedTools:        stringSet(request.Tools),
		CreatedAt:           now, LastUsedAt: now, ExpiresAt: now.Add(m.ttl),
	}
	m.mu.Lock()
	m.auths[token] = &entry{
		auth:       auth,
		maxExpires: now.Add(maxTTL),
	}
	m.mu.Unlock()
	return cloneAuthorization(auth), nil
}

func (m *Manager) Validate(
	ctx context.Context, token string, kind Kind, runID string,
) (Authorization, *status.Error) {
	if m == nil {
		return Authorization{}, status.ProjectScopeRequired("核心执行授权未接线")
	}
	token = strings.TrimSpace(token)
	if token == "" {
		return Authorization{}, status.ProjectScopeRequired("缺少核心签发的执行授权")
	}
	if ctx == nil {
		ctx = context.Background()
	}
	now := m.now().UTC()

	m.mu.Lock()
	entry, ok := m.auths[token]
	if !ok {
		m.mu.Unlock()
		return Authorization{}, status.ProjectScopeClosed("执行授权不存在或已失效，请由核心重新签发")
	}
	if entry.revoked || !now.Before(entry.auth.ExpiresAt) {
		delete(m.auths, token)
		m.mu.Unlock()
		return Authorization{}, status.ProjectScopeClosed("执行授权已过期或已撤销")
	}
	if kind != "" && entry.auth.Kind != kind {
		m.mu.Unlock()
		return Authorization{}, status.ProjectScopeClosed("执行授权不适用于当前动作")
	}
	if runID != "" && entry.auth.RunID != runID {
		m.mu.Unlock()
		return Authorization{}, status.ProjectScopeClosed("执行授权不属于当前运行")
	}
	auth := cloneAuthorization(entry.auth)
	m.mu.Unlock()

	if auth.Kind == KindChat {
		if m.scopes == nil {
			return Authorization{}, status.ProjectScopeClosed("项目作用域管理器未接线")
		}
		active, serr := m.scopes.ActiveScope(auth.ScopeID, auth.WindowID)
		if serr != nil || active.ProjectID != auth.ProjectID ||
			(auth.Generation != 0 && active.Generation != auth.Generation) {
			m.Revoke(token)
			return Authorization{}, status.ProjectScopeClosed("发起对话的项目作用域已关闭、切换或失效")
		}
	} else {
		if m.scopes == nil || !m.scopes.HasActiveProject(auth.ProjectID) {
			return Authorization{}, status.ProjectScopeClosed("项目当前没有活动作用域，不能继续派发")
		}
	}
	if m.store != nil {
		project, perr := m.store.GetProject(ctx, auth.ProjectID)
		if perr != nil {
			return Authorization{}, status.ProjectScopeClosed("项目不存在或已不可用")
		}
		if project.Status == "archived" {
			if m.scopes != nil {
				m.scopes.InvalidateProject(auth.ProjectID)
			}
			return Authorization{}, status.ProjectArchivedError("项目已归档，不能继续执行")
		}
	}

	m.mu.Lock()
	if current, ok := m.auths[token]; ok && !current.revoked {
		updatedNow := m.now().UTC()
		current.auth.LastUsedAt = updatedNow
		nextExpiry := updatedNow.Add(m.ttl)
		if nextExpiry.After(current.maxExpires) {
			nextExpiry = current.maxExpires
		}
		current.auth.ExpiresAt = nextExpiry
		auth.LastUsedAt = updatedNow
		auth.ExpiresAt = nextExpiry
	}
	m.mu.Unlock()
	return auth, nil
}

func (m *Manager) Revoke(token string) {
	if m == nil {
		return
	}
	m.mu.Lock()
	delete(m.auths, strings.TrimSpace(token))
	m.mu.Unlock()
}

func (m *Manager) RevokeRun(kind Kind, runID string) {
	if m == nil {
		return
	}
	runID = strings.TrimSpace(runID)
	m.mu.Lock()
	for token, entry := range m.auths {
		if entry.auth.Kind == kind && entry.auth.RunID == runID {
			delete(m.auths, token)
		}
	}
	m.mu.Unlock()
}

func (m *Manager) RevokeSession(sessionID string) {
	if m == nil {
		return
	}
	sessionID = strings.TrimSpace(sessionID)
	m.mu.Lock()
	for token, entry := range m.auths {
		if entry.auth.Kind == KindChat && entry.auth.SessionID == sessionID {
			delete(m.auths, token)
		}
	}
	m.mu.Unlock()
}

func (m *Manager) TokenForRun(kind Kind, runID string) string {
	if m == nil {
		return ""
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	for token, entry := range m.auths {
		if entry.auth.Kind == kind && entry.auth.RunID == strings.TrimSpace(runID) &&
			!entry.revoked {
			return token
		}
	}
	return ""
}

func (m *Manager) InvalidateAll() {
	if m == nil {
		return
	}
	m.mu.Lock()
	m.auths = make(map[string]*entry)
	m.mu.Unlock()
}

func ContextFor(parent context.Context, auth Authorization) context.Context {
	if parent == nil {
		parent = context.Background()
	}
	return projectscope.WithContext(parent, projectscope.Resolved{
		Class: projectscope.ClassProject, ScopeID: auth.ScopeID,
		WindowID: auth.WindowID, ProjectID: auth.ProjectID,
		Generation: auth.Generation,
	})
}

func BackgroundFor(auth Authorization) context.Context {
	return ContextFor(context.Background(), auth)
}

func cloneAuthorization(in Authorization) Authorization {
	out := in
	out.AllowedCapabilities = cloneSet(in.AllowedCapabilities)
	out.AllowedTools = cloneSet(in.AllowedTools)
	return out
}

func stringSet(values []string) map[string]bool {
	out := make(map[string]bool, len(values))
	for _, value := range values {
		if key := strings.TrimSpace(value); key != "" {
			out[key] = true
		}
	}
	return out
}

func cloneSet(in map[string]bool) map[string]bool {
	out := make(map[string]bool, len(in))
	for key, value := range in {
		out[key] = value
	}
	return out
}

func randomToken() (string, error) {
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	return hex.EncodeToString(raw), nil
}
