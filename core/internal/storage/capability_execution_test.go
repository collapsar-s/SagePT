package storage

import (
	"context"
	"sync"
	"testing"
	"time"
)

func TestCapabilityExecutionClaimIsAtomicAndReplayable(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	project := mustProject(t, s, "能力执行项目")
	session := NewSession("能力执行会话", project.ID)
	if err := s.CreateSession(ctx, session); err != nil {
		t.Fatal(err)
	}
	row := CapabilityExecutionRow{
		IdempotencyKey: "cap-key-1",
		CapabilityID:   "report.generate",
		Operation:      "generate",
		SessionID:      session.ID,
		ProjectID:      project.ID,
		UserMessageID:  "m1",
		ArgsHash:       "hash",
	}

	start := make(chan struct{})
	type claimResult struct {
		claimed bool
		err     string
	}
	results := make(chan claimResult, 2)
	var wg sync.WaitGroup
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			_, claimed, err := s.ClaimCapabilityExecution(ctx, row, time.Now().Add(-time.Hour))
			if err != nil {
				results <- claimResult{err: err.Message}
				return
			}
			results <- claimResult{claimed: claimed}
		}()
	}
	close(start)
	wg.Wait()
	close(results)

	claimedCount := 0
	for result := range results {
		if result.err != "" {
			t.Fatalf("并发占位失败: %s", result.err)
		}
		if result.claimed {
			claimedCount++
		}
	}
	if claimedCount != 1 {
		t.Fatalf("同一幂等键只能有一个请求获得执行权，实际 %d", claimedCount)
	}

	ok, err := s.CompleteCapabilityExecution(
		ctx, row.IdempotencyKey, CapabilityExecutionSucceeded,
		`{"Status":"succeeded","BusinessRef":"report-1"}`, "report-1", "", 0)
	if err != nil || !ok {
		t.Fatalf("收口幂等记录失败: ok=%v err=%v", ok, err)
	}
	replay, claimed, err := s.ClaimCapabilityExecution(
		ctx, row, time.Now().Add(-time.Hour))
	if err != nil || claimed {
		t.Fatalf("终态再次请求必须重放而不是执行: claimed=%v err=%v", claimed, err)
	}
	if replay.Status != CapabilityExecutionSucceeded ||
		replay.BusinessRef != "report-1" ||
		replay.ResultJSON == "" {
		t.Fatalf("重放记录不完整: %+v", replay)
	}
}

func TestCapabilityExecutionStaleRunningClaimCanBeTakenOver(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	project := mustProject(t, s, "能力接管项目")
	session := NewSession("能力接管会话", project.ID)
	if err := s.CreateSession(ctx, session); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	row := CapabilityExecutionRow{
		IdempotencyKey: "cap-stale",
		CapabilityID:   "workflow.draft.create",
		Operation:      "create",
		SessionID:      session.ID,
		ProjectID:      project.ID,
		UserMessageID:  "m1",
		ArgsHash:       "hash",
		StartedAtMS:    now.Add(-2 * time.Hour).UnixMilli(),
		StartedAt:      now.Add(-2 * time.Hour).Format(time.RFC3339Nano),
	}
	if _, claimed, err := s.ClaimCapabilityExecution(ctx, row, now.Add(-time.Hour)); err != nil ||
		!claimed {
		t.Fatalf("建立滞留占位失败: claimed=%v err=%v", claimed, err)
	}
	retried := row
	retried.StartedAtMS = now.UnixMilli()
	retried.StartedAt = now.Format(time.RFC3339Nano)
	got, claimed, err := s.ClaimCapabilityExecution(
		ctx, retried, now.Add(-time.Hour))
	if err != nil || !claimed || got.StartedAtMS != retried.StartedAtMS {
		t.Fatalf("超过外层上限的 running 占位应可被接管: got=%+v claimed=%v err=%v",
			got, claimed, err)
	}
}
