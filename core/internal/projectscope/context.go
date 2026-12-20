// Package projectscope implements the in-memory project scope signed by core.
package projectscope

import "context"

const (
	// ScopeHeader carries the opaque scope identifier issued by core.
	ScopeHeader = "x-sagept-scope-id"
	// WindowHeader carries the client window identifier bound to the scope.
	WindowHeader = "x-sagept-window-id"
)

// MethodClass is the access class assigned to every public gRPC method.
type MethodClass string

const (
	ClassProject  MethodClass = "project"
	ClassPlatform MethodClass = "platform"
	ClassInternal MethodClass = "internal"
)

// Resolved is the immutable project access context injected by core.
type Resolved struct {
	Class      MethodClass
	ScopeID    string
	WindowID   string
	ProjectID  string
	Generation uint64
}

type contextKey struct{}

// WithContext injects a resolved access context. It is only called by core
// after method classification and scope validation have succeeded.
func WithContext(ctx context.Context, resolved Resolved) context.Context {
	return context.WithValue(ctx, contextKey{}, resolved)
}

// FromContext returns the access context injected by core. Internal execution
// paths that do not originate from a public RPC do not carry one.
func FromContext(ctx context.Context) (Resolved, bool) {
	resolved, ok := ctx.Value(contextKey{}).(Resolved)
	return resolved, ok
}
