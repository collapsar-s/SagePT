package server

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"sort"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// builtinSystemKnowledge is the installation-provided, read-only system
// knowledge catalog. Its release is derived deterministically from the build
// version and the catalog content hash; it never includes project data.
func builtinSystemKnowledge() []storage.SystemKnowledgeSeed {
	return []storage.SystemKnowledgeSeed{
		{
			ID:        "system:methodology:baseline",
			LogicalID: "sys.methodology.baseline",
			Title:     "安全测试基础方法",
			Collection: storage.KnowledgeCollectionSystem,
			Meta:      `{"format":"md","tags":["系统知识","方法论"]}`,
			Content: "# 安全测试基础方法\n\n" +
				"1. 先确认授权范围（RoE）与目标边界，再开始信息收集。\n" +
				"2. 信息收集 → 资产梳理 → 漏洞验证 → 风险确认 → 报告输出，每一步保留可复现证据。\n" +
				"3. 证据应包含原始请求、响应与复现步骤；不记录无关的个人敏感数据。\n" +
				"4. 发现需在授权范围内验证，禁止对未授权目标执行破坏性测试。\n",
		},
		{
			ID:        "system:reporting:evidence",
			LogicalID: "sys.reporting.evidence",
			Title:     "漏洞验证与报告取证规范",
			Collection: storage.KnowledgeCollectionSystem,
			Meta:      `{"format":"md","tags":["系统知识","报告规范"]}`,
			Content: "# 漏洞验证与报告取证规范\n\n" +
				"- 每条漏洞至少记录：位置、复现请求、响应证据、影响说明与修复建议。\n" +
				"- 风险评级应说明依据（可利用性、影响范围、所需权限）。\n" +
				"- 报告只引用当前项目或明确选择的平台共享资料；跨项目资料不得作为证据。\n" +
				"- 结论无法复现时应如实标注“待确认”，不得夸大或编造证据。\n",
		},
	}
}

func systemKnowledgeManifestHash(docs []storage.SystemKnowledgeSeed) string {
	ordered := append([]storage.SystemKnowledgeSeed(nil), docs...)
	sort.Slice(ordered, func(i, j int) bool { return ordered[i].ID < ordered[j].ID })
	h := sha256.New()
	for _, d := range ordered {
		_, _ = h.Write([]byte(d.ID + "|" + d.LogicalID + "|" + d.Collection + "|" + d.Title + "|" + d.Content + "\n"))
	}
	return hex.EncodeToString(h.Sum(nil))
}

// SystemKnowledgeReleaseForBuild returns the exact installation version string
// used to bind the system knowledge rows to this build.
func SystemKnowledgeReleaseForBuild(productVersion string) (string, string) {
	docs := builtinSystemKnowledge()
	manifest := systemKnowledgeManifestHash(docs)
	return productVersion + "#" + manifest[:12], manifest
}

// SeedSystemKnowledge installs/updates the system knowledge for this build.
// It is idempotent; old-release system docs become hidden by the allowed-set
// formula and are cleaned up only after the release marker moves forward.
func SeedSystemKnowledge(ctx context.Context, deps Deps, productVersion string) (int, *status.Error) {
	release, manifest := SystemKnowledgeReleaseForBuild(productVersion)
	docs := builtinSystemKnowledge()
	changed := 0
	err := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		changed, e = deps.Store.SeedSystemKnowledgeTx(ctx, tx, release, manifest, docs)
		return e
	})
	if err != nil {
		return 0, status.As(err)
	}
	if changed > 0 && deps.Audit != nil {
		detail, _ := json.Marshal(map[string]any{
			"release": release, "manifest_hash": manifest, "installed": changed,
		})
		_, _ = deps.Audit.Append(ctx, audit.Record{
			EventType: "knowledge_system_installed", Actor: audit.ActorSystem, Source: "core",
			Target: "system_knowledge", Detail: string(detail),
		})
	}
	return changed, nil
}
