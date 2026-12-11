package server

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// ---------------------------------------------------------------- 存储占用（★ C-45）

// 四个桶必须**恒为四项、顺序固定** —— 界面按 key 取中文名与配额，
// 少一项就有一块卡片是空的（且"缺位"与"量不到"是两种事实，不能靠缺位表达）。
func TestGetStorageUsageReportsFourBucketsInFixedOrder(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	root := h.deps.Cfg.DataRoot

	// 造两处真实占用：向量库与「文件目录」各放一个已知大小的文件。
	writeSizedFile(t, filepath.Join(root, "vectors", "chroma", "seg.bin"), 1024)
	writeSizedFile(t, filepath.Join(root, "exports", "report.pdf"), 2048)

	res, err := pb.NewSystemServiceClient(conn).GetStorageUsage(
		context.Background(), &pb.GetStorageUsageRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if got := res.GetStatus().GetCode(); got != "" {
		t.Fatalf("成功时不应带错误码，实际 %q", got)
	}

	items := res.GetItems()
	if len(items) != 4 {
		t.Fatalf("应恒为四项，实际 %d 项", len(items))
	}
	wantOrder := []string{"business", "audit", "vector", "files"}
	for i, want := range wantOrder {
		if items[i].GetKey() != want {
			t.Fatalf("第 %d 项应为 %s，实际 %s（顺序是契约的一部分）", i, want, items[i].GetKey())
		}
	}

	byKey := map[string]*pb.StorageUsage{}
	for _, it := range items {
		byKey[it.GetKey()] = it
	}

	// 业务库与审计链由 harness 建过库 → 必须量到非零。
	if n := byKey["business"].GetBytes(); n <= 0 {
		t.Fatalf("业务库应有非零占用（sagept.db 已建），实际 %d", n)
	}
	if n := byKey["audit"].GetBytes(); n <= 0 {
		t.Fatalf("审计链应有非零占用（audit.db 已建），实际 %d", n)
	}
	// 造出来的两处：**不许比造进去的还小**（少了就说明没真的遍历）。
	if n := byKey["vector"].GetBytes(); n < 1024 {
		t.Fatalf("向量库应至少 1024 字节，实际 %d", n)
	}
	if n := byKey["files"].GetBytes(); n < 2048 {
		t.Fatalf("文件目录应至少 2048 字节（exports/ 归它），实际 %d", n)
	}

	// 四块全部量得到、且都健康。
	for _, it := range items {
		if !it.GetMeasurable() {
			t.Fatalf("%s 应量得到，实际 measurable=false（note=%q）", it.GetKey(), it.GetNote())
		}
		if !it.GetHealthy() {
			t.Fatalf("%s 应健康，实际 healthy=false（note=%q）", it.GetKey(), it.GetNote())
		}
		if it.GetNote() != "" {
			t.Fatalf("%s 健康时 note 应为空串，实际 %q", it.GetKey(), it.GetNote())
		}
	}

	// path 是**核心实测时用的路径**（不是界面拼的）：
	// 三个库给独占目录，「文件目录」给实际计入的顶层目录。
	if got := byKey["business"].GetPath(); got != "database/" {
		t.Fatalf("业务库 path 应为 database/，实际 %q", got)
	}
	if got := byKey["audit"].GetPath(); got != "audit/" {
		t.Fatalf("审计链 path 应为 audit/，实际 %q", got)
	}
	if got := byKey["vector"].GetPath(); got != "vectors/" {
		t.Fatalf("向量库 path 应为 vectors/，实际 %q", got)
	}
	if got := byKey["files"].GetPath(); !strings.Contains(got, "exports/") {
		t.Fatalf("文件目录应列出实际计入的顶层目录（含 exports/），实际 %q", got)
	} else {
		// 三个库的目录**不许**出现在「文件目录」那一行里（那就等于重复计数）。
		for _, own := range []string{"database/", "audit/", "vectors/"} {
			if strings.Contains(got, own) {
				t.Fatalf("文件目录的 path 不该包含 %s（它属于别的桶），实际 %q", own, got)
			}
		}
	}
}

// joinPaths 的边界：空 → 空串（界面据此整行不显示）；超过 4 项 → 前 4 项 + 等。
func TestJoinPathsEdges(t *testing.T) {
	if got := joinPaths(nil); got != "" {
		t.Fatalf("没有额外目录时应返回空串，实际 %q", got)
	}
	if got := joinPaths([]string{"exports/"}); got != "exports/" {
		t.Fatalf("单项应原样返回，实际 %q", got)
	}
	four := []string{"a/", "b/", "c/", "d/"}
	if got := joinPaths(four); got != "a/、b/、c/、d/" {
		t.Fatalf("四项应全列，实际 %q", got)
	}
	five := append(append([]string{}, four...), "e/")
	if got := joinPaths(five); got != "a/、b/、c/、d/等" {
		t.Fatalf("超过四项应截断并加「等」，实际 %q", got)
	}
}

// ⚠️ 关键边界：**目录不存在 ≠ 量不到**。
// 目录不存在 = "这一块还没有数据" = **真的是 0 字节**（measurable 仍为 true），
// 但自身**不可用**（healthy=false + 人话原因）。
// 若把这种情况报成 measurable=false，界面会显示「—」，使用者就分不清
// "还没建索引"与"读不了磁盘"了。
func TestGetStorageUsageMissingDirIsZeroBytesNotUnmeasurable(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	// harness 只建了 database/ 与 audit/，没有 vectors/。
	res, err := pb.NewSystemServiceClient(conn).GetStorageUsage(
		context.Background(), &pb.GetStorageUsageRequest{})
	if err != nil {
		t.Fatal(err)
	}

	var vector *pb.StorageUsage
	for _, it := range res.GetItems() {
		if it.GetKey() == "vector" {
			vector = it
		}
	}
	if vector == nil {
		t.Fatal("向量库那一项不该缺位 —— 缺位与量不到是两种事实")
	}
	if !vector.GetMeasurable() {
		t.Fatal("目录不存在应报「真的是 0 字节」（measurable=true），而不是「量不到」")
	}
	if vector.GetBytes() != 0 {
		t.Fatalf("目录不存在时占用应为 0，实际 %d", vector.GetBytes())
	}
	if vector.GetHealthy() {
		t.Fatal("目录不存在时不许报健康 —— 那会让使用者以为向量检索可用")
	}
	if vector.GetNote() == "" {
		t.Fatal("不健康必须带人话原因（界面要把它显示出来）")
	}
}

// 代号 → 桶的映射：**认不得的一律算「文件目录」**。
// 这是「文件目录」的定义（= 除三个库之外的全部），不是兜底猜测。
func TestStorageKeyOfFallsBackToFiles(t *testing.T) {
	cases := map[string]string{
		"database": "business",
		"audit":    "audit",
		"vectors":  "vector",
		"exports":  "files",
		"models":   "files",
		"runtime":  "files",
		"README":   "files",
	}
	for dirName, want := range cases {
		if got := storageKeyOf(dirName); got != want {
			t.Fatalf("目录 %q 应归入 %s，实际 %s", dirName, want, got)
		}
	}
}

// 上报顺序是契约的一部分（界面按下标取值），单独钉一次。
func TestStorageKeysOrderIsStable(t *testing.T) {
	want := []string{"business", "audit", "vector", "files"}
	if len(storageKeys) != len(want) {
		t.Fatalf("应有 %d 个桶，实际 %d", len(want), len(storageKeys))
	}
	for i := range want {
		if storageKeys[i] != want[i] {
			t.Fatalf("第 %d 个桶应为 %s，实际 %s", i, want[i], storageKeys[i])
		}
	}
	// 每个桶都要有自己独占的目录映射，否则「文件目录」会把某一库重复计一遍。
	for _, key := range []string{"business", "audit", "vector"} {
		if storageOwnDirs[key] == "" {
			t.Fatalf("%s 缺少独占目录映射", key)
		}
	}
	if _, ok := storageOwnDirs["files"]; ok {
		t.Fatal("「文件目录」是「其余全部」，不该有独占目录")
	}
}

// ⚠️ 另一条边界：**读不动 = 量不到**（measurable=false），界面必须显示「—」。
// 与上一条（目录不存在 = 真的是 0）是**两种不同的如实**，混了就会把
// "读不了磁盘"显示成"占用 0 字节"。
//
// 顺带钉住：**单块读不动不许影响别的块**（业务库/审计链照常量、照常报健康）。
func TestGetStorageUsageUnreadableDirIsUnmeasurableAndLocal(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root 不受目录权限限制，跑不出这个形态")
	}
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	root := h.deps.Cfg.DataRoot

	// 先造出真实占用，再把这个子目录变成读不了。
	chroma := filepath.Join(root, "vectors", "chroma")
	writeSizedFile(t, filepath.Join(chroma, "seg.bin"), 1024)
	if err := os.Chmod(chroma, 0o000); err != nil {
		t.Skipf("改不了目录权限：%v", err)
	}
	// ⚠️ 必须还原权限，否则 t.TempDir 收尾删不掉（cleanup 后进先出，这条先跑）。
	t.Cleanup(func() { _ = os.Chmod(chroma, 0o750) })

	res, err := pb.NewSystemServiceClient(conn).GetStorageUsage(
		context.Background(), &pb.GetStorageUsageRequest{})
	if err != nil {
		t.Fatal(err)
	}

	byKey := map[string]*pb.StorageUsage{}
	for _, it := range res.GetItems() {
		byKey[it.GetKey()] = it
	}

	vector := byKey["vector"]
	if vector.GetMeasurable() {
		t.Fatal("目录读不动时必须报「量不到」（measurable=false）—— 报 0 会让人以为占用很小")
	}
	if vector.GetHealthy() {
		t.Fatal("读不动时不许报健康")
	}
	if vector.GetNote() == "" {
		t.Fatal("量不到必须带人话原因")
	}

	// 单块失败不许扩散。
	if !byKey["business"].GetMeasurable() || !byKey["business"].GetHealthy() {
		t.Fatal("向量库读不动不该影响业务库那一块")
	}
	if !byKey["audit"].GetMeasurable() || !byKey["audit"].GetHealthy() {
		t.Fatal("向量库读不动不该影响审计链那一块")
	}
	if n := byKey["business"].GetBytes(); n <= 0 {
		t.Fatalf("业务库应照常量到非零占用，实际 %d", n)
	}
}

// 占用遍历的 TTL 缓存（2026-10-25）：TTL 内复用 —— 目录变了占用也纹丝不动；
// TTL 置 0 立即重走，新文件必须被量进去。**可用性半场不进缓存**（永远现查），
// 本条只钉占用。
func TestStorageWalkCacheWithinTTL(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	client := pb.NewSystemServiceClient(conn)
	ctx := context.Background()
	root := h.deps.Cfg.DataRoot

	writeSizedFile(t, filepath.Join(root, "exports", "a.bin"), 1000)
	byKeyOf := func(res *pb.GetStorageUsageResponse) map[string]*pb.StorageUsage {
		m := map[string]*pb.StorageUsage{}
		for _, it := range res.GetItems() {
			m[it.GetKey()] = it
		}
		return m
	}
	res1, err := client.GetStorageUsage(ctx, &pb.GetStorageUsageRequest{})
	if err != nil {
		t.Fatal(err)
	}
	f1 := byKeyOf(res1)["files"].GetBytes()

	// TTL 内再放一个文件再取：占用必须一克不变（复用了缓存）。
	// 若重走了，files 桶会多出 500。
	writeSizedFile(t, filepath.Join(root, "exports", "b.bin"), 500)
	res2, err := client.GetStorageUsage(ctx, &pb.GetStorageUsageRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if got := byKeyOf(res2)["files"].GetBytes(); got != f1 {
		t.Fatalf("TTL 内应复用缓存（files=%d），实际重走了（files=%d）", f1, got)
	}

	// TTL 置 0 → 立即重走，新文件必须被量进去（应严格变大）。
	old := storageWalkTTL
	storageWalkTTL = 0
	defer func() { storageWalkTTL = old }()
	res3, err := client.GetStorageUsage(ctx, &pb.GetStorageUsageRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if got := byKeyOf(res3)["files"].GetBytes(); got <= f1 {
		t.Fatalf("TTL=0 应重走并量到新文件（应 > %d），实际 %d", f1, got)
	}
}

func writeSizedFile(t *testing.T, path string, size int) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatalf("建目录失败: %v", err)
	}
	if err := os.WriteFile(path, make([]byte, size), 0o600); err != nil {
		t.Fatalf("写文件失败: %v", err)
	}
}
