package server

import (
	"context"
	"embed"
	"fmt"
	"sort"
	"strings"

	"gopkg.in/yaml.v3"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// 预置规则**打进二进制**（go:embed），不靠仓库相对路径读 ——
// 发布物里没有源码目录，"在我机器上能跑"是最典型的一类假绿。
//
// ⚠️ **为什么放在 `internal/server/pocs/`，而不是需求文档建议的 `core/assets/pocs/`**：
//  1. `go:embed` **只能引用本包目录或其子目录** —— 放 `core/assets/` 就得在那里
//     新起一个包，而设计 §3.7.3 的目标树里没有它（本项目"照着树走、不自己起一个包"）；
//  2. 需求文档自己写明"**位置由开发定**，但必须打进发布物"。
//
//go:embed pocs/*.yaml
var presetPocFS embed.FS

// presetTag 是预置规则在 `pocs.tags` 里的标记。
//
// ⚠️ **为什么用标签，而不是需求文档给的另一个选项"名称加前缀「预置-」"**：
//  1. `pocs` 表**没有 `note` 列**，另一个选项在库里根本放不下（表结构不动是硬约束）；
//  2. 名称会**进漏洞记录** —— 扫描命中时 `vulns.title` 就是规则名
//     （见 `executor/vuln_scan.go`），给名字加前缀等于让每条预置规则
//     扫出来的漏洞标题都带一串噪声；
//  3. 标签是**既有列**、详情页已经在显示、而且**能被列表关键词搜到**：
//     搜 `preset` 就能把预置规则一次找齐，正好满足"便于清理"这个诉求。
//
// 界面另外拿它渲染「来源」列（预置 / 自建）。
const presetTag = "preset"

// presetIndexFile 是清单文件名（本体在同目录的其它 *.yaml 里）。
const presetIndexFile = "index.yaml"

type presetIndexEntry struct {
	File string `yaml:"file"`
	Name string `yaml:"name"`
}

type presetIndexDoc struct {
	Presets []presetIndexEntry `yaml:"presets"`
}

// PresetRule 是一条预置规则：清单里的**显示名** + 从本体解析出来的字段。
//
// ⚠️ 类型 / 严重程度 / 声明端口**只从本体来**（`DescribePoc`），清单里不写第二遍 ——
// 同一件事写两处必然分叉。
type PresetRule struct {
	File       string
	Name       string
	Definition string
	Type       string
	Severity   string
	ScopePorts []int
}

// LoadPresetPocs 读出打进二进制的预置规则，逐条**用执行器的解析器**校验。
//
// 为什么在这里就校验（而不是等扫描时才暴露）：
// 这些规则随二进制发布，写错一条的后果是"扫描时**静默少跑一条**"——
// 执行器对解析失败的规则是**跳过 + 记日志**，使用者要翻执行日志才发现。
// 在读的时候把问题顶出来，比那强得多。
//
// 三类校验（都由 `preset_pocs_test.go` 全量盯着）：
//  1. **清单与本体的完整性**：每个规则文件都要有条目，每个条目都要有文件 ——
//     "加了个文件忘了登记"是最容易发生的一种；
//  2. **本体能被解析**（`executor.DescribePoc`，与执行时同一份解析器）；
//  3. **字段合法**：类型是三种之一、严重程度是五档之一、名字非空。
func LoadPresetPocs() ([]PresetRule, error) {
	raw, err := presetPocFS.ReadFile("pocs/" + presetIndexFile)
	if err != nil {
		return nil, fmt.Errorf("读预置清单失败: %w", err)
	}
	var idx presetIndexDoc
	if err := yaml.Unmarshal(raw, &idx); err != nil {
		return nil, fmt.Errorf("预置清单 %s 解析失败: %w", presetIndexFile, err)
	}

	entries, err := presetPocFS.ReadDir("pocs")
	if err != nil {
		return nil, fmt.Errorf("读预置规则目录失败: %w", err)
	}
	onDisk := map[string]bool{}
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".yaml") || e.Name() == presetIndexFile {
			continue
		}
		onDisk[e.Name()] = true
	}
	listed := map[string]bool{}
	out := make([]PresetRule, 0, len(idx.Presets))
	for _, item := range idx.Presets {
		file := strings.TrimSpace(item.File)
		name := strings.TrimSpace(item.Name)
		if file == "" || name == "" {
			return nil, fmt.Errorf("预置清单里有条目缺 file 或 name：%+v", item)
		}
		if listed[file] {
			return nil, fmt.Errorf("预置清单里 %s 出现了两次", file)
		}
		listed[file] = true

		body, rerr := presetPocFS.ReadFile("pocs/" + file)
		if rerr != nil {
			return nil, fmt.Errorf("预置清单点了 %s，但读不到这个文件：%w", file, rerr)
		}
		definition := string(body)
		doc, derr := executor.DescribePoc(definition)
		if derr != nil {
			return nil, fmt.Errorf("预置规则 %s 本体不合法（执行器解析不过）：%w", file, derr)
		}
		if !storage.ValidPocType(doc.Type) {
			return nil, fmt.Errorf("预置规则 %s 的类型「%s」不是 %v 之一",
				file, doc.Type, storage.PocTypes())
		}
		if !storage.ValidVulnSeverity(doc.Severity) {
			return nil, fmt.Errorf("预置规则 %s 的严重程度「%s」不合法（五档之一）",
				file, doc.Severity)
		}
		out = append(out, PresetRule{
			File: file, Name: name, Definition: definition,
			Type: doc.Type, Severity: doc.Severity, ScopePorts: doc.ScopePorts,
		})
	}
	// 有文件没登记 = 加了规则却忘了写清单，那条规则永远不会被导入。
	var missing []string
	for f := range onDisk {
		if !listed[f] {
			missing = append(missing, f)
		}
	}
	if len(missing) > 0 {
		sort.Strings(missing)
		return nil, fmt.Errorf("有预置规则文件没写进清单：%s", strings.Join(missing, " / "))
	}
	return out, nil
}

// ImportPresetPocs 把**随程序发布**的预置规则导进 POC 库。
//
// 幂等：同一份内容已存在时计为「跳过」，不重复入库 —— 判重落在
// `installPocOne` 里，与手工登记**同一条入库路径**（红线 R-3：不许绕过校验与审计）。
//
// ⚠️ **失败条目逐条点名**（不静默）：一条坏规则不该毁掉整次导入，
// 也不该悄悄消失 —— 与执行器"跳过的事必须写进日志"同一口径。
//
// ⚠️ 请求里**没有任何参数**：导入的是"程序自带的这一套"，没有可选项。
// 将来若要支持"选一部分导入"，那时再加字段（现在加等于提前设计）。
func (s *pocServer) ImportPresetPocs(
	ctx context.Context, _ *pb.ImportPresetPocsRequest,
) (*pb.ImportPresetPocsResponse, error) {
	rules, err := LoadPresetPocs()
	if err != nil {
		// 预置规则坏了 = **发布物**的问题，不是使用者的输入问题 —— 如实这么说。
		// 这种"自带的清单读不出来"绝不能表现成"导入成功 0 条"。
		return &pb.ImportPresetPocsResponse{Status: ToPB(status.Internal(
			"预置规则读不出来（这是程序自带清单的问题，不是你的操作）：%v", err))}, nil
	}

	out := &pb.ImportPresetPocsResponse{Total: int32(len(rules)), Status: OK()}
	for _, r := range rules {
		_, already, ierr := s.installPocOne(ctx, pocInstallSpec{
			Name:       r.Name,
			Type:       r.Type,
			Definition: r.Definition,
			Severity:   r.Severity,
			ScopePorts: r.ScopePorts,
			Tags:       []string{presetTag},
			Via:        "preset",
		})
		switch {
		case ierr != nil:
			// 逐条点名：哪一条、为什么。不合并成一句"有 K 条失败"。
			out.Failed = append(out.Failed, &pb.PresetPocFailure{
				Name:   r.Name,
				Reason: fmt.Sprintf("%s（%s）", ierr.Message, r.File),
			})
		case already:
			out.Skipped++
		default:
			out.Installed++
		}
	}
	return out, nil
}
