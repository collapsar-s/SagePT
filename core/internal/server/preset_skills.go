package server

import (
	"context"
	"database/sql"
	"fmt"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// preset_skills.go —— 随程序发布的**预置技能**（设计方案 §6.3.3「典型技能」）。
//
// ## 为什么要有这一份
//
// 技能表是"智能体运行能调用什么"的唯一来源（`tools.AITools` 按智能体
// 绑定的已启用技能派生）。空表 = 智能体一个工具都拿不到 —— 那不该是刚装好
// 程序时的默认状态（AI 对话不直接执行技能）。
// 所以随程序带一份开箱可用的能力清单，**首次启动装一次**（`SeedPresetSkills`）。
//
// ## 为什么写在 Go 里，而不是像 POC 预置那样放 YAML
//
// POC 预置放 YAML，是因为每条规则本体是几十行、且要交给执行器的解析器校验；
// 技能每条只有七八个短字段，而且**绑定工具必须在装载时就解析得出来**
// （`tools.Resolve`）—— 写成代码能让"绑了个不存在的工具"在 `go test` 阶段就红，
// 而不是等使用者点了导入才报。数据文件在这里的收益为零，代价是多一层解析与
// "有文件没登记"的一致性检查。
//
// ## 为什么清单里没有"全端口扫描"
//
// 它是唯一的破坏性工具，会惊动目标。要不要让它出现在智能体手里是**使用者的
// 产品决定**，不是随程序预置的默认值 —— 想用的人自己建一条技能绑上
// （建出来默认是关的，还要再手动打开一次）。预置这一批只放**开箱安全**的八条，
// 由 `preset_skills_test.go` 钉住。
//
// ## 判重与幂等
//
// 按**技能名**判重（`skills.name` 上有 UNIQUE 约束，技能名是它在四处被选中时的
// 唯一人话标识）。同名已存在 → 计「跳过」，不覆盖、不报错 ——
// 使用者改过的那条不该被下一次导入打回原样。
const presetSeedKey = "skills_presets_seeded"

// presetSeedDone 是"已经装过一次"的标记值。
const presetSeedDone = "1"

// PresetSkill 是一条预置技能。
//
// ⚠️ 这里**没有风险级别、没有产出结构** —— 它们是派生字段（从绑定工具现算，
// 见 `skillServer.toPBSkill`）。预置清单里写一份副本就会在改工具时漂移。
type PresetSkill struct {
	Name        string
	Category    string
	Description string
	// Tool 是绑定工具的**落库代号**（`tools.Builtin*`）。技能表存的就是它。
	Tool string
	// TimeoutSeconds = 0 表示"用绑定工具的默认超时"（不是"超时为 0 秒"）。
	TimeoutSeconds int64
}

// presetSkillList 是预置清单本体。
//
// 顺序即界面上的默认排列顺序（技能列表按技能名排序，与这里无关）——
// 这里按"从发现到验证"的作业顺序写，便于人工核对。
func presetSkillList() []PresetSkill {
	return []PresetSkill{
		{
			Name: "IP 存活探测", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinIpSweep,
			Description: "对授权的 IP / 网段逐个做 ICMP 存活探测，先弄清哪些地址活着",
		},
		{
			Name: "端口探测", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinPortScan,
			Description: "对目标主机的常用端口做 TCP 连接探测，看哪些端口开放",
		},
		{
			Name: "子域名收集", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinSubdomain,
			Description: "用内置常用前缀做 DNS 字典枚举，收集目标的子域名",
		},
		{
			Name: "DNS 记录解析", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinDnsRecords,
			Description: "解析目标域名的常见记录（A / AAAA / CNAME / MX / TXT / NS）",
		},
		{
			Name: "HTTP 探测", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinHttpProbe,
			Description: "对目标 Web 端口发少量 GET 请求，取状态码与页面标题",
		},
		{
			Name: "Web 指纹识别", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinFingerprint,
			Description: "从响应头、页面特征与 Cookie 识别目标用了哪些已知组件",
		},
		{
			Name: "目录发现", Category: storage.SkillCategoryRecon,
			Tool:        tools.BuiltinDirscan,
			Description: "按内置常用路径字典探测目录与文件（带软 404 识别，去假发现）",
		},
		{
			Name: "漏洞检测", Category: storage.SkillCategoryVuln,
			Tool:        tools.BuiltinVulnScan,
			Description: "用 POC 规则库对目标做漏洞检测，命中会写进漏洞台账并留证据",
		},
	}
}

// LoadPresetSkills 读出预置技能并**逐条校验**。
//
// 为什么在这里就校验（而不是等导入时才暴露）：这一份随二进制发布，
// 写错一条的后果是"使用者点了导入，界面上少了一条、而他不知道为什么"。
// 在装载时把问题顶出来，比那强得多。
//
// 四类校验（都由 `preset_skills_test.go` 全量盯着）：
//  1. 名字非空且**不重复**（重名会让导入把第二条静默跳过）；
//  2. 分类在五类之内（否则核心的写入校验会拒，导入时才发现）；
//  3. **绑定的工具解析得出来**（走唯一解析入口 `tools.Resolve`）；
//  4. **不是破坏性工具** —— 预置只放开箱安全的能力（见文件头）；
//  5. 参数约定合法（复用工具那一份，必须带 `additionalProperties: false`）。
func LoadPresetSkills() ([]PresetSkill, error) {
	list := presetSkillList()
	seen := make(map[string]bool, len(list))
	for _, ps := range list {
		name := strings.TrimSpace(ps.Name)
		if name == "" {
			return nil, fmt.Errorf("预置技能里有条目没有名字")
		}
		if seen[name] {
			return nil, fmt.Errorf("预置技能名重复：%s（技能名唯一，重名会让导入把第二条静默跳过）", name)
		}
		seen[name] = true
		if !storage.ValidSkillCategory(ps.Category) {
			return nil, fmt.Errorf("预置技能「%s」的分类「%s」不是 %v 之一",
				name, ps.Category, storage.SkillCategories())
		}
		spec, _, verdict := tools.Resolve("", ps.Tool)
		if verdict != tools.VerdictOK {
			return nil, fmt.Errorf("预置技能「%s」绑的工具 %q 解析不了（内置登记表里没有它）",
				name, ps.Tool)
		}
		if spec.RiskLevel == tools.RiskDestructive {
			return nil, fmt.Errorf("预置技能「%s」绑的是破坏性工具 %s —— 预置只放开箱安全的能力，"+
				"要用的使用者自己建一条（建出来默认是关的）", name, spec.DisplayName)
		}
		if serr := storage.ValidateSkillInputSchema(presetSkillInputSchema()); serr != nil {
			return nil, fmt.Errorf("预置技能的参数约定不合法：%s", serr.Message)
		}
	}
	return list, nil
}

// presetSkillInputSchema 是预置技能的参数约定。
//
// ⚠️ **直接复用工具那一份**（`tools.AIToolParameters`）而不是另写一段 JSON：
// 技能能填的参数不该比它绑定的工具接受的更多，也不该更少到用不了。
// 写第二份的后果是"改了一处、另一处还留着旧参数"，而模型会照着旧的那份填。
func presetSkillInputSchema() string {
	return string(tools.AIToolParameters())
}

// importPresetSkills 把预置技能装一遍。
//
// 幂等：同名已存在 → 计「跳过」，不覆盖（使用者改过的那条不该被导入打回原样）。
//
// ⚠️ **走与手工新建完全相同的那条写入路径**（`createSkillWithAudit`，
// 审计三段式 + 存储层校验）—— 红线 R-3：不许绕过校验与审计。
// 与 POC 预置导入（`ImportPresetPocs`）同一口径。
//
// ⚠️ **失败条目逐条点名**（不合并成一句"有 K 条失败"）：一条坏预置要能被
// 指名道姓地找出来。`LoadPresetSkills` 已经把"读不出来"挡在前面，
// 所以这里的失败基本只剩"同名撞了别的东西"这类运行时情况。
func importPresetSkills(ctx context.Context, deps Deps) (
	installed, skipped int, failed []*pb.PresetSkillFailure, serr *status.Error,
) {
	if _, ok := projectscope.FromContext(ctx); !ok {
		// 预置导入是平台目录操作：显式走平台上下文，避免把旧待归类技能
		// （owner_kind=unassigned）误当成“平台已有同名技能”而跳过重新装入。
		ctx = projectscope.WithContext(ctx, projectscope.Resolved{
			Class: projectscope.ClassPlatform,
		})
	}
	list, err := LoadPresetSkills()
	if err != nil {
		// 预置清单坏了 = **发布物**的问题，不是使用者的输入问题 —— 如实这么说。
		// 这种"自带的清单读不出来"绝不能表现成"导入成功 0 条"。
		return 0, 0, nil, status.Internal(
			"预置技能读不出来（这是程序自带清单的问题，不是你的操作）：%v", err)
	}

	s := &skillServer{deps: deps}
	for _, ps := range list {
		// 幂等判据：同名已存在 → 跳过，**不覆盖**（使用者改过的那条不该被打回原样）。
		// ⚠️ 判在调用之前：`createSkillWithAudit` 撞名会报 ALREADY_EXISTS
		// （那是手工新建要看到的错误），预置导入不能把它当成失败。
		exists, eerr := deps.Store.SkillNameExists(ctx, ps.Name)
		if eerr != nil {
			failed = append(failed, &pb.PresetSkillFailure{Name: ps.Name, Reason: eerr.Message})
			continue
		}
		if exists {
			skipped++
			continue
		}

		spec, _, verdict := tools.Resolve("", ps.Tool)
		if verdict != tools.VerdictOK {
			// 装载时校验过，正常到不了这里；真到了也不静默跳过。
			failed = append(failed, &pb.PresetSkillFailure{
				Name: ps.Name, Reason: fmt.Sprintf("绑定的工具 %q 当前解析不了", ps.Tool),
			})
			continue
		}
		sk := storage.NewSkill(ps.Name, ps.Category, spec.Name,
			presetSkillInputSchema(), initialSkillStatus(spec))
		sk.Description = ps.Description
		sk.TimeoutSeconds = ps.TimeoutSeconds

		if werr := s.createSkillWithAudit(ctx, sk, "preset"); werr != nil {
			failed = append(failed, &pb.PresetSkillFailure{Name: ps.Name, Reason: werr.Message})
			continue
		}
		installed++
	}
	return installed, skipped, failed, nil
}

// ImportPresetSkills 是界面上「导入预置技能」按钮的落点（幂等，可重复点）。
func (s *skillServer) ImportPresetSkills(
	ctx context.Context, _ *pb.ImportPresetSkillsRequest,
) (*pb.ImportPresetSkillsResponse, error) {
	installed, skipped, failed, serr := importPresetSkills(ctx, s.deps)
	if serr != nil {
		return &pb.ImportPresetSkillsResponse{Status: ToPB(serr)}, nil
	}
	list, _ := LoadPresetSkills()
	return &pb.ImportPresetSkillsResponse{
		Total: int32(len(list)), Installed: int32(installed),
		Skipped: int32(skipped), Failed: failed, Status: OK(),
	}, nil
}

// SeedPresetSkills 在**从没装过预置**时装一次（核心启动时调用）。
//
// 为什么要有这一步：技能表是"智能体运行能调用什么"的唯一来源。空表 = 智能体
// 一个工具都拿不到 —— 那不该是刚装好程序时的默认状态。装一次之后，智能体
// 绑上这些技能就能执行；AI 对话本身仍不直接持有执行能力。
//
// ⚠️ **只装一次**：settings 里落一个标记（`presetSeedKey`）。之后即使使用者
// 把预置技能全删了，也不会在下次启动被塞回来 —— **删掉是使用者的决定，
// 不是"数据丢了"**，这一点与审计自愈那种"补回没发生的事"正好相反。
//
// ⚠️ **失败不拦启动**（与 `FailStaleRuns` 同一取舍）：它是补数据，不是前置条件。
// 调用方如实把结果打出来即可 —— 那时 AI 只是"没有工具可用"，核心照常。
func SeedPresetSkills(ctx context.Context, deps Deps) (int, *status.Error) {
	if strings.TrimSpace(deps.Store.GetSettingWithDefault(ctx, presetSeedKey, "")) == presetSeedDone {
		return 0, nil
	}
	installed, _, failed, serr := importPresetSkills(ctx, deps)
	if serr != nil {
		return 0, serr
	}
	if len(failed) > 0 {
		// 有装不进去的**就不落标记**：下次启动再试一遍。
		// 落标记等于把这几条永久漏掉，而它们本该是"开箱可用"的一部分。
		names := make([]string, 0, len(failed))
		for _, f := range failed {
			names = append(names, fmt.Sprintf("「%s」%s", f.Name, f.Reason))
		}
		return installed, status.Internal("预置技能有 %d 条没装进去：%s",
			len(failed), strings.Join(names, "；"))
	}

	ver, verr := deps.Store.SettingVersion(ctx, presetSeedKey)
	if verr != nil {
		return installed, verr
	}
	if werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return deps.Store.SetSettingTx(ctx, tx, presetSeedKey, presetSeedDone, ver)
	}); werr != nil {
		return installed, status.As(werr)
	}
	return installed, nil
}
