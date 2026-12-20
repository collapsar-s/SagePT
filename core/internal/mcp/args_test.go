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
		{"空对象", `{}`, "缺少必填参数 `project`"},
		{"null", `null`, "缺少必填参数 `project`"},
		{"空串参数", ``, "缺少必填参数 `project`"},
		{"缺 target", `{"project":"内部演练"}`, "缺少必填参数 `target`"},
		{"target 全是空格", `{"project":"内部演练","target":"   "}`, "`target` 不能为空"},
		{"project 类型不对", `{"project":123,"target":"example.com"}`, "参数 `project` 应是字符串"},
		{"ports 类型不对", `{"project":"a","target":"b","ports":"80,443"}`, "参数 `ports` 应是整数数组"},
		{"ports 里不是整数", `{"project":"a","target":"b","ports":[80,"443"]}`, "参数 `ports` 应是整数数组"},
		{"端口越界（大）", `{"project":"a","target":"b","ports":[70000]}`, "端口 `70000` 不合法"},
		{"端口越界（零）", `{"project":"a","target":"b","ports":[0]}`, "端口 `0` 不合法"},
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
	// 最小：只给两个必填项（ports 是选填，方案 D-13）。
	args, bad := parseCallArgs(json.RawMessage(`{"project":"内部演练","target":"example.com"}`))
	if bad != "" {
		t.Fatalf("最小参数应通过，实际 %q", bad)
	}
	if args.Project != "内部演练" || args.Target != "example.com" || len(args.Ports) != 0 {
		t.Fatalf("解析结果不对：%+v", args)
	}

	// 完整：带上 ports 与 idem_key，且首尾空白被裁掉。
	args, bad = parseCallArgs(json.RawMessage(
		`{"project":" 内部演练 ","target":" 10.0.0.5 ","ports":[22,80],"idem_key":" k1 "}`))
	if bad != "" {
		t.Fatalf("完整参数应通过，实际 %q", bad)
	}
	if args.Project != "内部演练" || args.Target != "10.0.0.5" {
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
	_, missing := parseCallArgs(json.RawMessage(`{"target":"example.com"}`))
	_, wrongType := parseCallArgs(json.RawMessage(`{"project":true,"target":"example.com"}`))
	if missing == wrongType {
		t.Fatalf("两种错误提示不该相同：%q", missing)
	}
	if !strings.Contains(missing, "缺少") || !strings.Contains(wrongType, "应是字符串") {
		t.Fatalf("提示措辞不对：%q / %q", missing, wrongType)
	}
}
