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

const MCPServiceName = "sagept-mcp"

type McpBinding struct {
	ID         string
	Service    string
	ProjectID  string
	ScopeID    string
	WindowID   string
	Generation uint64
	CreatedAt  time.Time
}

type McpBindingManager struct {
	mu           sync.Mutex
	scopes       *projectscope.Manager
	store        *storage.Store
	binding      *McpBinding
	serviceCheck func() (running bool, highRiskAllowed bool)
}

func NewMcpBindingManager(
	scopes *projectscope.Manager, store *storage.Store,
) *McpBindingManager {
	return &McpBindingManager{scopes: scopes, store: store}
}

func (m *McpBindingManager) SetServiceCheck(
	check func() (running bool, highRiskAllowed bool),
) {
	if m == nil {
		return
	}
	m.mu.Lock()
	m.serviceCheck = check
	m.mu.Unlock()
}

func (m *McpBindingManager) ServiceRunning() bool {
	if m == nil {
		return false
	}
	m.mu.Lock()
	check := m.serviceCheck
	m.mu.Unlock()
	if check == nil {
		return false
	}
	running, _ := check()
	return running
}

func (m *McpBindingManager) HighRiskAllowed() bool {
	if m == nil {
		return false
	}
	m.mu.Lock()
	check := m.serviceCheck
	m.mu.Unlock()
	if check == nil {
		return false
	}
	_, highRisk := check()
	return highRisk
}

func (m *McpBindingManager) Bind(ctx context.Context) (McpBinding, *status.Error) {
	if m == nil {
		return McpBinding{}, status.Internal("MCP 项目绑定管理器未接线")
	}
	resolved, ok := projectscope.FromContext(ctx)
	if !ok || resolved.Class != projectscope.ClassProject ||
		strings.TrimSpace(resolved.ProjectID) == "" {
		return McpBinding{}, status.ProjectScopeRequired("必须先在本地打开项目，才能显式绑定 MCP 服务")
	}
	scope, serr := m.scopes.ActiveScope(resolved.ScopeID, resolved.WindowID)
	if serr != nil || scope.ProjectID != resolved.ProjectID {
		return McpBinding{}, status.ProjectScopeClosed("当前项目作用域已失效，不能绑定 MCP 服务")
	}
	if m.store != nil {
		project, perr := m.store.GetProject(ctx, resolved.ProjectID)
		if perr != nil {
			return McpBinding{}, status.ProjectScopeClosed("项目不存在或已不可用")
		}
		if project.Status == "archived" {
			return McpBinding{}, status.ProjectArchivedError("项目已归档，不能绑定 MCP 服务")
		}
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	if m.binding != nil {
		if active, ok := m.activeLocked(ctx); ok && active.ProjectID != resolved.ProjectID {
			return McpBinding{}, status.Conflict(
				"MCP 服务已绑定到另一个打开的项目，请先解绑后再绑定当前项目")
		}
	}
	id, err := randomBindingID()
	if err != nil {
		return McpBinding{}, status.Internal("生成 MCP 绑定标识失败: %v", err)
	}
	binding := &McpBinding{
		ID: id, Service: MCPServiceName,
		ProjectID: resolved.ProjectID, ScopeID: resolved.ScopeID,
		WindowID: resolved.WindowID, Generation: scope.Generation,
		CreatedAt: time.Now().UTC(),
	}
	m.binding = binding
	return *binding, nil
}

func (m *McpBindingManager) Unbind(ctx context.Context) *status.Error {
	if m == nil {
		return status.Internal("MCP 项目绑定管理器未接线")
	}
	resolved, ok := projectscope.FromContext(ctx)
	if !ok || resolved.Class != projectscope.ClassProject ||
		strings.TrimSpace(resolved.ProjectID) == "" {
		return status.ProjectScopeRequired("必须先在本地打开项目，才能解绑 MCP 服务")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.binding == nil {
		return nil
	}
	if m.binding.ProjectID != resolved.ProjectID {
		return status.ProjectObjectNotFound("当前项目内不存在")
	}
	m.binding = nil
	return nil
}

func (m *McpBindingManager) Resolve(
	ctx context.Context, service string,
) (McpBinding, *status.Error) {
	if m == nil {
		return McpBinding{}, status.ProjectScopeRequired("外部 MCP 尚未接线项目绑定")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.binding == nil {
		return McpBinding{}, status.ProjectScopeRequired(
			"外部 MCP 服务尚未绑定当前打开项目；请先在 SagePT 中显式绑定")
	}
	if service = strings.TrimSpace(service); service != "" && service != m.binding.Service {
		return McpBinding{}, status.ProjectScopeRequired("MCP 服务标识与当前绑定不一致")
	}
	active, ok := m.activeLocked(ctx)
	if !ok {
		archived := false
		if m.store != nil {
			if project, err := m.store.GetProject(ctx, m.binding.ProjectID); err == nil &&
				project.Status == "archived" {
				archived = true
			}
		}
		m.binding = nil
		if archived {
			return McpBinding{}, status.ProjectArchivedError(
				"项目已归档，MCP 绑定已失效")
		}
		return McpBinding{}, status.ProjectScopeClosed(
			"MCP 绑定所在项目作用域已关闭或失效，必须重新显式绑定")
	}
	return active, nil
}

func (m *McpBindingManager) Current(ctx context.Context) (McpBinding, bool) {
	if m == nil {
		return McpBinding{}, false
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	active, ok := m.activeLocked(ctx)
	if !ok && m.binding != nil {
		m.binding = nil
	}
	return active, ok
}

func (m *McpBindingManager) Clear() {
	if m == nil {
		return
	}
	m.mu.Lock()
	m.binding = nil
	m.mu.Unlock()
}

func (m *McpBindingManager) activeLocked(ctx context.Context) (McpBinding, bool) {
	if m.binding == nil {
		return McpBinding{}, false
	}
	if m.scopes == nil {
		return McpBinding{}, false
	}
	scope, serr := m.scopes.ActiveScope(m.binding.ScopeID, m.binding.WindowID)
	if serr != nil || scope.ProjectID != m.binding.ProjectID ||
		scope.Generation != m.binding.Generation {
		return McpBinding{}, false
	}
	if m.store != nil {
		project, perr := m.store.GetProject(ctx, m.binding.ProjectID)
		if perr != nil || project.Status == "archived" {
			return McpBinding{}, false
		}
	}
	return *m.binding, true
}

func randomBindingID() (string, error) {
	raw := make([]byte, 24)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	return hex.EncodeToString(raw), nil
}
