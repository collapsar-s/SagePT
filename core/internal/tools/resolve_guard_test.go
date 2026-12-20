package tools

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

// resolve_guard_test.go —— **结构防回流断言**：工具解析只允许有一个入口
// （E-1 收口，2026-09-22）。
//
// ## 它守的是什么
//
// 「先查内置注册表、再查外部工具登记」这一对调用**只允许出现在本包内部**
// （resolve.go 的 Resolve）。谁在别处又拼一遍，就是第二份解析 ——
// 两份靠人工同步，而**同类漏洞已经漏过两次**（Start() 一次、RetryTask 一次，
// 都是"只查内置注册表"造成的判据漂移）。
//
// ## 为什么用语法树而不是扫文本
//
// 扫文本会把**注释里解释来龙去脉的引用**也算成违规（本项目踩过这个坑：
// 静态断言别用裸词匹配）。go/parser 只留下真正的调用表达式，注释与字符串
// 里的同名字样一律不算 —— 这样别处写「曾有个 tools.ResolveExternal 入口」
// 之类的说明不会误伤。
//
// ## 阳性对照（必须有）
//
// 扫描本身会空转：路径写错、过滤条件失效都会让"没发现违规"静默成立。
// 所以末尾断言**真的看到了** `tools.Resolve` 的调用点 —— 那正说明收口是
// 接上的（server 与 executor 都改调唯一入口了），而不是扫描没跑起来。

// toolResolutionCalls 返回一份文件里对 tools 包的调用名集合。
func toolResolutionCalls(path string) (map[string]bool, error) {
	f, err := parser.ParseFile(token.NewFileSet(), path, nil, 0)
	if err != nil {
		return nil, err
	}
	called := map[string]bool{}
	ast.Inspect(f, func(n ast.Node) bool {
		call, ok := n.(*ast.CallExpr)
		if !ok {
			return true
		}
		sel, ok := call.Fun.(*ast.SelectorExpr)
		if !ok {
			return true
		}
		pkg, ok := sel.X.(*ast.Ident)
		if !ok || pkg.Name != "tools" {
			return true
		}
		called[sel.Sel.Name] = true
		return true
	})
	return called, nil
}

func TestNoSecondToolResolutionEntry(t *testing.T) {
	// 取绝对路径：WalkDir 的第一站是根目录自身，相对路径 "../.." 的名字是 ".."，
	// 会被下面"跳过点目录"那条规则连根一起跳过（实测踩到：扫描到 0 个文件）。
	root, aerr := filepath.Abs(filepath.Join("..", "..")) // core/
	if aerr != nil {
		t.Fatalf("取 core/ 绝对路径失败：%v", aerr)
	}
	var (
		offenders  []string
		resolveUse []string
		scanned    int
	)
	werr := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			name := d.Name()
			// gen/ 是生成代码、testdata 与点目录不是产品代码
			if name == "gen" || name == "testdata" || strings.HasPrefix(name, ".") {
				return fs.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		called, perr := toolResolutionCalls(path)
		if perr != nil {
			// 解析不了的文件不当成违规（避免误报），但也不计入扫描数
			return nil
		}
		scanned++
		rel, _ := filepath.Rel(root, path)
		if called["Get"] && called["ResolveExternal"] {
			// "先查内置、再查外部" = 第二份解析
			offenders = append(offenders, rel)
		}
		if called["Resolve"] {
			resolveUse = append(resolveUse, rel)
		}
		return nil
	})
	if werr != nil {
		t.Fatalf("扫描 %s 失败：%v", root, werr)
	}

	// 阳性对照：扫描必须真的读到了文件、也真的看到了唯一入口的调用点。
	if scanned == 0 {
		t.Fatalf("扫描到 0 个非测试 .go 文件 —— 这条断言没有上岗（路径或过滤条件失效），不算通过")
	}
	if len(resolveUse) == 0 {
		t.Fatalf("扫描到 0 处 tools.Resolve 调用 —— 没有人在用唯一入口（或路径失效），不算通过")
	}

	if len(offenders) > 0 {
		sort.Strings(offenders)
		t.Fatalf("发现第二份工具解析：%s\n"+
			"工具解析的**唯一入口**是 tools.Resolve（internal/tools/resolve.go）。\n"+
			"要判「这个工具名能不能用」，请调它；不要在别处重写"+
			"「先查内置注册表、再查外部登记」—— 那份判定有且只能有一处，\n"+
			"否则早晚会漂移（同类漏洞已出过两次：Start() 与 RetryTask() 各漏一处）。",
			strings.Join(offenders, " / "))
	}
}
