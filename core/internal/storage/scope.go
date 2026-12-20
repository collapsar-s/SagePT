package storage

import (
	"context"
	"strings"

	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

// scopeProjectID enforces the project access decision injected by the gRPC
// interceptor. A platform context may never reach project-owned storage, and a
// project scope may never select another project through a request parameter.
//
// No access context means an internal core operation (maintenance,
// already-dispatched task, migration, or storage unit test). Public RPCs always
// arrive through the interceptor with either a project or platform context.
func scopeProjectID(ctx context.Context, requested string) (string, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return requested, nil
	}
	if resolved.Class == projectscope.ClassPlatform {
		return "", status.PlatformScopeRejected("平台上下文不能读取或写入项目业务数据")
	}
	if resolved.Class != projectscope.ClassProject || resolved.ProjectID == "" {
		return "", status.ProjectScopeRequired("缺少有效项目作用域")
	}
	if requested != "" && requested != resolved.ProjectID {
		return "", status.ProjectObjectNotFound("当前项目内不存在")
	}
	return resolved.ProjectID, nil
}

// requireScopedProject is used by object-ID operations that have no project
// parameter in their public request. It still requires a project context for
// every public RPC and keeps direct internal storage calls available.
func requireScopedProject(ctx context.Context) (string, *status.Error) {
	return scopeProjectID(ctx, "")
}

// projectColumnScope returns an optional " AND <column> = ?" predicate.
// Public RPCs always carry a project context; internal maintenance paths
// (background workers, startup cleanup) do not and must remain able to run.
func projectColumnScope(
	ctx context.Context, column string,
) (string, []any, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return "", nil, serr
	}
	if projectID == "" {
		return "", nil, nil
	}
	return " AND " + column + " = ?", []any{projectID}, nil
}

// catalogOwnership normalizes ownership for mixed platform/project catalogs.
// Unlike project-only rows, a platform template write is allowed under the
// explicit platform RPC context, while project RPC contexts may only create
// project-owned copies.
func catalogOwnership(
	ctx context.Context, ownerKind, projectID string,
) (string, string, *status.Error) {
	ownerKind = strings.TrimSpace(ownerKind)
	projectID = strings.TrimSpace(projectID)
	resolved, ok := projectscope.FromContext(ctx)
	if ok {
		switch resolved.Class {
		case projectscope.ClassPlatform:
			if ownerKind != "platform" {
				return "", "", status.PlatformScopeRejected(
					"平台上下文只能写平台目录对象")
			}
			return "platform", "", nil
		case projectscope.ClassProject:
			if ownerKind != "project" || resolved.ProjectID == "" {
				return "", "", status.PlatformScopeRejected(
					"项目上下文只能写本项目对象")
			}
			if projectID != "" && projectID != resolved.ProjectID {
				return "", "", status.ProjectObjectNotFound("当前项目内不存在")
			}
			return "project", resolved.ProjectID, nil
		default:
			return "", "", status.ProjectScopeRequired("缺少有效项目作用域")
		}
	}
	switch ownerKind {
	case "project":
		if projectID == "" {
			return "", "", status.InvalidArgument("项目归属对象必须有 project_id")
		}
	case "platform", "system":
		if projectID != "" {
			return "", "", status.InvalidArgument("平台目录对象不能携带 project_id")
		}
	default:
		return "", "", status.InvalidArgument(
			"写入必须显式声明 owner_kind=project/platform/system")
	}
	return ownerKind, projectID, nil
}
