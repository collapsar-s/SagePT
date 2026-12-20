package mcp

import (
	"encoding/json"
	"strings"
	"testing"
)

// A-18：缺参数必须**立刻**说清缺什么，且绝不能到建任务那一步。
// 参数层的四种错误各验一次（缺 / 空 / 类型不对 / 端口越界）。
func TestParseCallArgsRejectsBadInput(t *testing.T) {
	cases := []struct {
		name string
		raw  string
		want string // 期望错误正文里的关键词
	}{
		{"空对象", `{}`, "缺少必填参数 `target`"},
		{"null", `null`, "缺少必填参数 `target`"},
		{"空串参数", ``, "缺少必填参数 `target`"},
		{"target 全是空格", `{"target":"   "}`, "`target` 不能为空"},
		{"不再接受 project", `{"project":"内部演练","target":"example.com"}`, "不接受未知参数 `project`"},
		{"未知参数", `{"target":"example.com","extra":1}`, "不接受未知参数 `extra`"},
		{"ports 类型不对", `{"target":"b","ports":"80,443"}`, "参数 `ports` 应是整数数组"},
		{"ports 里不是整数", `{"target":"b","ports":[80,"443"]}`, "参数 `ports` 应是整数数组"},
		{"端口越界（大）", `{"target":"b","ports":[70000]}`, "端口 `70000` 不合法"},
		{"端口越界（零）", `{"target":"b","ports":[0]}`, "端口 `0` 不合法"},
		{"整个不是对象", `[1,2]`, "参数必须是一个 JSON 对象"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			_, bad := parseCallArgs(json.RawMessage(c.raw))
			if bad == "" {
				t.Fatalf("应报参数错误，实际通过了")
			}
			if !strings.Contains(bad, c.want) {
				t.Fatalf("错误正文应含 %q，实际 %q", c.want, bad)
			}
		})
	}
}

func TestParseCallArgsAcceptsMinimalAndFull(t *testing.T) {
	// 最小：只给必填 target（ports 是选填，方案 D-13）。
	args, bad := parseCallArgs(json.RawMessage(`{"target":"example.com"}`))
	if bad != "" {
		t.Fatalf("最小参数应通过，实际 %q", bad)
	}
	if args.Target != "example.com" || len(args.Ports) != 0 {
		t.Fatalf("解析结果不对：%+v", args)
	}

	// 完整：带上 ports 与 idem_key，且首尾空白被裁掉。
	args, bad = parseCallArgs(json.RawMessage(
		`{"target":" 10.0.0.5 ","ports":[22,80],"idem_key":" k1 "}`))
	if bad != "" {
		t.Fatalf("完整参数应通过，实际 %q", bad)
	}
	if args.Target != "10.0.0.5" {
		t.Fatalf("首尾空白应被裁掉：%+v", args)
	}
	if len(args.Ports) != 2 || args.Ports[0] != 22 || args.Ports[1] != 80 {
		t.Fatalf("ports 解析不对：%v", args.Ports)
	}
	if args.IdemKey != "k1" {
		t.Fatalf("idem_key 解析不对：%q", args.IdemKey)
	}
}

// "没传"与"传了但类型不对"必须给出**不同**的提示：
// 前者让模型补参数，后者让模型改参数 —— 合成一句它就不知道该干什么。
func TestParseCallArgsDistinguishesMissingFromWrongType(t *testing.T) {
	_, missing := parseCallArgs(json.RawMessage(`{}`))
	_, wrongType := parseCallArgs(json.RawMessage(`{"target":123}`))
	if missing == wrongType {
		t.Fatalf("两种错误提示不该相同：%q", missing)
	}
	if !strings.Contains(missing, "缺少") || !strings.Contains(wrongType, "应是字符串") {
		t.Fatalf("提示措辞不对：%q / %q", missing, wrongType)
	}
}
