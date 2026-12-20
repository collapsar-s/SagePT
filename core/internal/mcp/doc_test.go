package mcp

import (
	"strings"
	"testing"
	"unicode/utf8"
)

// buildStatus 造一份"运行中"的状态快照（含 A/B 两档工具与一把令牌）。
//
// 为什么要自己拼而不是真启动一次：`Doc()` 是**纯函数**（方案 §32），
// 它只该依赖传进来的 Status。真启动会把"文档内容"和"服务能不能起"两件事
// 绑在一起 —— 端口被占用时连文档都测不了，那是把两件事混成一件。
func buildStatus(highRisk bool) Status {
	st := Status{
		State:           StateRunning,
		Port:            DefaultPort,
		Endpoint:        Endpoint(DefaultPort),
		Listening:       true,
		Token:           "mcp_这种长度的明文令牌_不该出现在文档里_0123456789",
		HighRiskAllowed: highRisk,
	}
	st.TokenMasked = MaskToken(st.Token)
	for _, spec := range ExposedTools(highRisk) {
		st.Tools = append(st.Tools, ToolInfo{
			Name:        spec.Name,
			AIAlias:     spec.AIAlias,
			DisplayName: spec.DisplayName,
			RiskLevel:   spec.RiskLevel,
			Tier:        TierOf(spec),
			Description: describeTool(spec),
		})
	}
	return st
}

// A-12：说明书里**永不出现令牌全文**。
//
// 这条为什么必须断言：文档是拿来贴 wiki / 发群里的介质，一旦把令牌写进去，
// 等于把"能驱动扫描的凭据"公开发出去。而"复制配置"是剪贴板一次性动作，
// 两者的暴露面完全不同 —— 所以是两份东西，不是同一份的两种格式。
func TestDocNeverContainsToken(t *testing.T) {
	st := buildStatus(true)
	doc := Doc(st)

	if strings.Contains(doc, st.Token) {
		t.Fatalf("说明书里出现了令牌全文 —— A-12 破了。文档片段：%s", head(doc))
	}
	// 令牌的"后半段"也不许出现：掩码（前 6 位）可以露，其余不行。
	if len(st.Token) > 8 && strings.Contains(doc, st.Token[6:]) {
		t.Fatalf("说明书里出现了令牌的后半段（等于泄了全文）")
	}
	if !strings.Contains(doc, "到 SagePT 界面") {
		t.Fatalf("既然不给令牌，就必须写明去哪里拿 —— 否则文档是死路")
	}
}

// 端点必须来自 Status（唯一出处）：改端口后文档里的地址要跟着变。
func TestDocUsesEndpointFromStatus(t *testing.T) {
	st := buildStatus(false)
	st.Port = 18888
	st.Endpoint = Endpoint(st.Port)

	doc := Doc(st)
	if !strings.Contains(doc, Endpoint(18888)) {
		t.Fatalf("文档里的端点应等于 Status.Endpoint，实际：%s", head(doc))
	}
	if strings.Contains(doc, Endpoint(DefaultPort)) {
		t.Fatalf("文档里出现了出厂端口的旧地址 —— 端点被写死在文档里了")
	}
}

// 工具清单按档位分组：A 档在高危关闭时就有，B 档只有开了才出现。
func TestDocGroupsToolsByTier(t *testing.T) {
	lowOnly := buildStatus(false)
	doc := Doc(lowOnly)

	if !strings.Contains(doc, "默认开放") {
		t.Fatalf("缺 A 档分组标题")
	}
	if strings.Contains(doc, "高危（B 档") {
		t.Fatalf("高危没开时不该出现 B 档分组 —— 文档会让使用者以为高危已可用")
	}

	full := buildStatus(true)
	docFull := Doc(full)
	if !strings.Contains(docFull, "高危（B 档") {
		t.Fatalf("高危开了却没在文档里单列 B 档")
	}
	for _, info := range full.Tools {
		if !strings.Contains(docFull, info.AIAlias) {
			t.Fatalf("工具 %s 没出现在文档里", info.AIAlias)
		}
	}
}

// 真实 `Status()` 现在**总是**带回 B 档（供界面灰化展示，2026-10-18）。
// 说明书必须按档位过滤 —— 否则会出现"文档里写着、客户端一调 unknown tool"。
//
// ⚠️ 也不能静默少列：要写明"还有 2 个高危没开、去哪开"。
func TestDocOmitsLockedHighRiskFromCallableList(t *testing.T) {
	st := buildStatus(true) // 9 个
	st.HighRiskAllowed = false

	doc := Doc(st)
	for _, name := range []string{"全端口扫描", "漏洞扫描"} {
		if strings.Contains(doc, "- **"+name+"**") {
			t.Fatalf("高危未开启时 %s 不该出现在「可调用工具」列表里", name)
		}
	}
	if !strings.Contains(doc, "当前未开启") || !strings.Contains(doc, "允许高危工具") {
		t.Fatal("文档必须说明「还有高危工具没开、去哪开」，不能静默少列几个")
	}
}

// 文档得说清"现在服务是什么状态"—— 未启用时端点打不通是正常的，
// 不写这一句，使用者会以为是配置写错了。
func TestDocStatesCurrentState(t *testing.T) {
	stopped := buildStatus(false)
	stopped.State = StateStopped
	stopped.Listening = false
	stopped.Token = ""
	stopped.TokenMasked = ""

	doc := Doc(stopped)
	if !strings.Contains(doc, "未启用") {
		t.Fatalf("未启用时文档应写明「未启用」，实际：%s", head(doc))
	}
	if !strings.Contains(doc, ProtocolVersion) {
		t.Fatalf("文档应写明协议版本")
	}
}

func head(s string) string {
	if len(s) > 200 {
		return s[:200] + "…"
	}
	return s
}

// 说明书必须是**合法 UTF-8**。
//
// 这条挡的是一个真发生过的故障（2026-10-17 验收 ㊿）：工具描述里有中文，
// 早先按**字节**截断（`s[:117]`）会切在汉字中间，产出非法 UTF-8；
// gRPC 序列化当场失败 —— `GetMcpDoc` 报
// `grpc: error while marshaling: string field contains invalid UTF-8`，
// 而界面把它兜成"核心未连接"，于是使用者看到"导出失败：核心未连接"，
// 跑去重启核心，永远修不好。
//
// ⚠️ 断言只写 `utf8.ValidString` 还不够保险：**必须挑一个描述足够长的工具**
// （中文描述很容易超过 120 字节），否则短描述根本走不到截断分支 ——
// 那就是假绿。这里直接构造一条超长的中文描述，确保一定触发截断。
func TestDocIsValidUTF8(t *testing.T) {
	st := buildStatus(true)
	// 造一条明显会被截断的中文描述（150 个汉字 = 450 字节）。
	long := strings.Repeat("端口扫描用于发现目标主机上开放的 TCP 服务并识别其产品指纹。", 10)
	st.Tools[0].Description = long

	doc := Doc(st)
	if !utf8.ValidString(doc) {
		t.Fatalf("说明书不是合法 UTF-8 —— gRPC 会直接序列化失败（界面显示成「核心未连接」）")
	}
	if !strings.Contains(doc, "…") {
		t.Fatal("超长描述应被截断并标出省略号（否则这条断言没走到截断分支 = 假绿）")
	}
}
