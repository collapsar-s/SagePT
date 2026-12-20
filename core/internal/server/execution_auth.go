package server

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"strings"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

func decodeStrictJSON(raw []byte, out any) error {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(out); err != nil {
		return err
	}
	var extra any
	if err := decoder.Decode(&extra); err != io.EOF {
		if err == nil {
			return io.ErrUnexpectedEOF
		}
		return err
	}
	return nil
}

func issueExecutionAuthorization(
	ctx context.Context, deps Deps, request executionauth.IssueRequest,
) (executionauth.Authorization, *status.Error) {
	if deps.ExecAuth == nil {
		return executionauth.Authorization{}, status.Internal("执行授权管理器未接线")
	}
	resolved, ok := projectscope.FromContext(ctx)
	if !ok || resolved.Class != projectscope.ClassProject ||
		strings.TrimSpace(resolved.ProjectID) == "" {
		return executionauth.Authorization{}, status.ProjectScopeRequired(
			"只有有效项目作用域才能签发执行授权")
	}
	if strings.TrimSpace(request.ProjectID) == "" {
		request.ProjectID = resolved.ProjectID
	}
	if request.ProjectID != resolved.ProjectID {
		return executionauth.Authorization{}, status.ProjectObjectNotFound("当前项目内不存在")
	}
	request.ScopeID = resolved.ScopeID
	request.WindowID = resolved.WindowID
	request.Generation = resolved.Generation
	return deps.ExecAuth.Issue(request)
}

func validateExecutionAuthorization(
	ctx context.Context, deps Deps, token string, kind executionauth.Kind,
	runID string,
) (executionauth.Authorization, context.Context, *status.Error) {
	if deps.ExecAuth == nil {
		return executionauth.Authorization{}, ctx, status.ProjectScopeRequired(
			"核心执行授权未接线")
	}
	auth, serr := deps.ExecAuth.Validate(ctx, token, kind, runID)
	if serr != nil {
		return executionauth.Authorization{}, ctx, serr
	}
	return auth, executionauth.ContextFor(ctx, auth), nil
}

func executionAuthRPCError(serr *status.Error) *aibridge.RPCError {
	code := aibridge.CodeInvalidParams
	if serr != nil && serr.Code == status.CodeInternalError {
		code = aibridge.CodeInternalError
	}
	message := "执行授权校验失败"
	if serr != nil && serr.Message != "" {
		message = serr.Message
	}
	return &aibridge.RPCError{Code: code, Message: message}
}

func runLifecycleContext(projectID string) context.Context {
	return projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: strings.TrimSpace(projectID),
	})
}

func projectStillActive(deps Deps, projectID string) bool {
	if deps.Scopes == nil {
		return false
	}
	return deps.Scopes.HasActiveProject(strings.TrimSpace(projectID))
}
