package server

// payload.go 的「导入后自动建索引触发」（2026-10-05 批次②）。
//
// 四条腿：
//  1. 真导入且写入>0 → 触发（且 **fresh=false**：只补没算完的，不整库重算）；
//  2. 写入 0（全是已存在）→ 不触发（没有新数据，触发也是空转）；
//  3. dry_run 预览 → 不触发（什么都没写）；
//  4. 触发失败（专线报错）→ **导入仍成功**（导入是既成事实，不因触发失败而失败）。
//
// ⚠️ 触发经包级接缝 `vectorRebuildRequest` 换替身断言 —— `AIBridge` 是具体类型
//    `*aibridge.Supervisor`，塞不进假实现（见该变量的注释）。

import (
	"context"
	"errors"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
)

// 一份能稳定"写入 1 条新载荷"的导入数据（external_id 唯一，避免与样例撞）。
const triggerImportJSON = `{"meta":{"source":"触发测试","license":"CC0"},
 "payloads":[{"external_id":"trig-new-1","title":"触发样本","category":"XSS跨站脚本",
   "content":"<script>alert(1)</script>"}],"tools":[]}`

// spyRebuild 把唯一接缝换成替身，返回 (fresh 通道, 恢复函数)。
func spyRebuild(t *testing.T, started bool, err error) (<-chan bool, func()) {
	t.Helper()
	orig := vectorRebuildRequest
	ch := make(chan bool, 8)
	vectorRebuildRequest = func(_ context.Context, _ *aibridge.Supervisor,
		fresh bool) (bool, string, error) {
		ch <- fresh
		return started, "替身回执", err
	}
	return ch, func() { vectorRebuildRequest = orig }
}

func TestImportTriggersRebuildWhenRowsWritten(t *testing.T) {
	h := newHarness(t)
	cli := pb.NewKnowledgeServiceClient(dialWithToken(t, h.addr))
	ch, restore := spyRebuild(t, true, nil)
	defer restore()

	resp, err := cli.ImportPayloadData(context.Background(),
		&pb.ImportPayloadDataRequest{Mode: "merge", Data: []byte(triggerImportJSON)})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("导入失败: %v %s", err, resp.GetStatus().GetMessage())
	}
	if resp.GetPayloadsWritten() != 1 {
		t.Fatalf("应写入 1 条新载荷: %+v", resp)
	}
	select {
	case fresh := <-ch:
		if fresh {
			t.Fatalf("导入后触发必须 fresh=false（只补没算完的，不整库重算）")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("写入了新条目却没触发建索引 —— 图4 那个「干等十分钟」的缺口")
	}
}

func TestImportDoesNotTriggerRebuildWhenNothingWritten(t *testing.T) {
	h := newHarness(t)
	cli := pb.NewKnowledgeServiceClient(dialWithToken(t, h.addr))
	ctx := context.Background()

	// 第一次：真写入（触发一次，先消费掉，别把它的信号留到下一段）。
	ch1, restore1 := spyRebuild(t, true, nil)
	if _, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		Mode: "merge", Data: []byte(triggerImportJSON)}); err != nil {
		t.Fatalf("首次导入失败: %v", err)
	}
	<-ch1
	restore1()

	// 第二次：全部已存在 → 写入 0 → 不该触发。
	ch2, restore2 := spyRebuild(t, true, nil)
	defer restore2()
	resp, err := cli.ImportPayloadData(ctx, &pb.ImportPayloadDataRequest{
		Mode: "merge", Data: []byte(triggerImportJSON)})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("二次导入失败: %v", err)
	}
	if resp.GetPayloadsWritten() != 0 || resp.GetPayloadsSkipped() != 1 {
		t.Fatalf("二次导入应全部跳过: %+v", resp)
	}
	select {
	case <-ch2:
		t.Fatal("没有新条目时不该触发建索引（空转）")
	case <-time.After(300 * time.Millisecond):
	}
}

func TestImportDryRunDoesNotTriggerRebuild(t *testing.T) {
	h := newHarness(t)
	cli := pb.NewKnowledgeServiceClient(dialWithToken(t, h.addr))
	ch, restore := spyRebuild(t, true, nil)
	defer restore()

	resp, err := cli.ImportPayloadData(context.Background(),
		&pb.ImportPayloadDataRequest{DryRun: true, Mode: "merge",
			Data: []byte(triggerImportJSON)})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("预览失败: %v %s", err, resp.GetStatus().GetMessage())
	}
	select {
	case <-ch:
		t.Fatal("预览（dry_run）什么都没写，不该触发建索引")
	case <-time.After(300 * time.Millisecond):
	}
}

func TestImportSucceedsEvenWhenRebuildTriggerFails(t *testing.T) {
	h := newHarness(t)
	cli := pb.NewKnowledgeServiceClient(dialWithToken(t, h.addr))
	ch, restore := spyRebuild(t, false, errors.New("专线炸了"))
	defer restore()

	resp, err := cli.ImportPayloadData(context.Background(),
		&pb.ImportPayloadDataRequest{Mode: "merge", Data: []byte(triggerImportJSON)})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("触发失败不许连累导入: %v %+v", err, resp.GetStatus())
	}
	if resp.GetPayloadsWritten() != 1 {
		t.Fatalf("导入仍应成功写入: %+v", resp)
	}
	select {
	case <-ch:
	case <-time.After(2 * time.Second):
		t.Fatal("替身应被调用")
	}
	// 导入是既成事实：数据真的落库了（主表按 external_id 能查到）。
	exists, err := h.store.PayloadExternalExists(context.Background(), "trig-new-1", true)
	if err != nil || !exists {
		t.Fatalf("导入的数据应已落库: exists=%t err=%v", exists, err)
	}
}
