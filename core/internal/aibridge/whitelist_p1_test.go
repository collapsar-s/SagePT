package aibridge

import "testing"

func TestP3LegacyPeerMethodsAreNotReachable(t *testing.T) {
	for _, method := range []string{
		"knowledge.search",
		"knowledge.chunks",
		"knowledge.vector_report",
		"rag.search",
	} {
		if PeerMethodAllowed(method) {
			t.Errorf("旧无作用域 AI 回调不得进入白名单: %s", method)
		}
		if _, err := DispatchPeerRequest(method, nil); err == nil {
			t.Errorf("白名单闸门必须拒绝: %s", method)
		}
	}
	for _, method := range []string{"execution.check", "capability.invoke", "tool.invoke"} {
		if !PeerMethodAllowed(method) {
			t.Errorf("P3 执行授权回调必须在显式白名单里: %s", method)
		}
	}
}
