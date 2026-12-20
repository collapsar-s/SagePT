package server

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// 「三库一目录」的四个存储代号（★ C-45，2026-10-13）。
//
// ⚠️ **与界面 SPEC 的 key 一一对应**（`app/infrastructure/providers/specs/settings.py`
// 的 `DATA_RESOURCES`）—— 两边对不上时界面拿不到中文名与配额，只能显示裸代号。
// 有一条跨语言静态断言守着（`scripts/dev/check_backend_ui.py`）。
const (
	storageKeyBusiness = "business" // 业务库
	storageKeyAudit    = "audit"    // 审计链
	storageKeyVector   = "vector"   // 向量库
	storageKeyFiles    = "files"    // 文件目录
)

// storageKeys 是上报顺序 —— **固定**，不随文件系统遍历顺序变。
var storageKeys = []string{
	storageKeyBusiness, storageKeyAudit, storageKeyVector, storageKeyFiles,
}

// storageOwnDirs 是前三处存储各自独占的顶层子目录名（相对 DataRoot）。
//
// 「文件目录」= DataRoot 下**除这三个之外的全部** —— 这样四块加起来正好是 `data/`
// 的总量，不会出现"某一块不属于任何一类"（模型缓存在这里归「文件目录」）。
var storageOwnDirs = map[string]string{
	storageKeyBusiness: "database",
	storageKeyAudit:    "audit",
	storageKeyVector:   "vectors",
}

// GetStorageUsage 量一遍数据目录，按「三库一目录」分四个桶上报占用与自身可用性。
//
// 来源：设计方案 V6.2 §7.7.2 容量与归档的「磁盘配额」那一行（原设计只写了
// "监控 `data/` 目录大小"，没给接口与阈值）。★ C-45 的裁定见 §0.4.2 与 §8.1。
//
// 开销结构（2026-10-25）：**占用半场**（遍历目录）走短 TTL 缓存（measureStorage），
// **可用性半场**（storageHealth）永远现查 —— 占用不需要秒级实时，可用性必须即时。
//
// 边界（照全平台纪律）：
//   - 只回**事实**（字节数 / 量没量到 / 健不健康），**不回中文名与配额** ——
//     那两样是产品定义，归界面侧 `specs/settings.py`；
//   - **量不到就如实说量不到**（`measurable=false`），界面显示「—」。
//     **绝不吞掉错误返回一个偏小的数** —— 那会让人以为"占用很小"；
//   - 目录不存在 = **真的是 0 字节**（`measurable=true`, `bytes=0`），
//     与"读不动"是两回事（前者是"还没有数据"，后者是"读不了"）；
//   - 单块读不动**不影响别的块**，也不把它从列表里摘掉 ——
//     缺位与"量不到"是两种事实。
func (s *systemServer) GetStorageUsage(
	ctx context.Context, _ *pb.GetStorageUsageRequest,
) (*pb.GetStorageUsageResponse, error) {
	root := s.deps.Cfg.DataRoot
	w := s.measureStorage(root)

	items := make([]*pb.StorageUsage, 0, len(storageKeys))
	for _, key := range storageKeys {
		healthy, note := true, ""
		if !w.measurable[key] {
			// 读不动 = 既不健康也量不到，原因用同一条。
			healthy, note = false, w.why[key]
		} else {
			healthy, note = s.storageHealth(ctx, key, root)
		}
		items = append(items, &pb.StorageUsage{
			Key:        key,
			Bytes:      w.sizes[key],
			Measurable: w.measurable[key],
			Healthy:    healthy,
			Note:       note,
			Path:       w.paths[key],
		})
	}

	return &pb.GetStorageUsageResponse{Items: items, Status: OK()}, nil
}

// storageWalkTTL 是占用遍历结果的缓存时长。
//
// `GetStorageUsage` 的遍历半场每次被调都 `filepath.WalkDir` 走一遍整个 data/
// —— 每次进「数据管理」页签都量一遍。模型缓存 / 导出文件是上万小文件的形态，
// 遍历会随文件数变慢；而"占用"不需要秒级实时（界面横幅明说这是实测值，
// 从未承诺实时）。**可用性不进缓存**（storageHealth 每次现查）。
var storageWalkTTL = 30 * time.Second // 测试可置 0 = 每次重走

// storageWalkResult 是一次遍历的产物。四个 map 的键都是存储代号（storageKeys）。
type storageWalkResult struct {
	at         time.Time
	sizes      map[string]int64
	measurable map[string]bool
	why        map[string]string
	paths      map[string]string
}

// measureStorage 取遍历结果：TTL 内复用上一次，过期（或 TTL=0）现量一遍。
// 并发未命中时可能有两个协程同时重走 —— 后写覆盖，结果等价，不值得上单飞。
func (s *systemServer) measureStorage(root string) *storageWalkResult {
	s.walkMu.Lock()
	c := s.walkCache
	s.walkMu.Unlock()
	if c != nil && storageWalkTTL > 0 && time.Since(c.at) < storageWalkTTL {
		return c
	}
	r := s.walkStorage(root)
	s.walkMu.Lock()
	s.walkCache = r
	s.walkMu.Unlock()
	return r
}

// walkStorage 现量一遍数据目录（GetStorageUsage 原遍历半场，无缓存版本）。
func (s *systemServer) walkStorage(root string) *storageWalkResult {
	sizes := map[string]int64{}
	measurable := map[string]bool{}
	why := map[string]string{}
	paths := map[string]string{}
	for _, key := range storageKeys {
		measurable[key] = true
		if dir := storageOwnDirs[key]; dir != "" {
			paths[key] = dir + "/"
		}
	}

	entries, rerr := os.ReadDir(root)
	if rerr != nil {
		// 连数据根都读不了：四项一律「量不到」，共用同一句原因。**不编 0**。
		for _, key := range storageKeys {
			measurable[key] = false
			why[key] = "读取数据目录失败：" + rerr.Error()
		}
	} else {
		var others []string
		for _, e := range entries {
			key := storageKeyOf(e.Name())
			if key == storageKeyFiles && e.IsDir() {
				others = append(others, e.Name()+"/")
			}
			n, err := entrySize(filepath.Join(root, e.Name()), e)
			if err != nil {
				// 只有这一块读不动：只标这一块，别的桶照常累计。
				measurable[key] = false
				why[key] = "统计占用失败：" + err.Error()
				continue
			}
			sizes[key] += n
		}
		// 「文件目录」量的是"其余全部"，把实际计入的顶层目录如实列出来。
		// os.ReadDir 已按文件名排序 → 这里天然是确定顺序。
		paths[storageKeyFiles] = joinPaths(others)
	}
	return &storageWalkResult{
		at: time.Now(), sizes: sizes, measurable: measurable, why: why, paths: paths,
	}
}

// joinPaths 把「文件目录」实际计入的顶层目录拼成一行。
//
// 最多列 4 项，多了加「等」—— 目录多的时候整行会撑爆卡片（那是给人看的摘要，
// 不是清单）。一项都没有（数据根下只有那三个库）时返回空串，
// 界面据此**整行不显示**，而不是显示一个孤零零的分隔符。
func joinPaths(names []string) string {
	if len(names) == 0 {
		return ""
	}
	if len(names) > 4 {
		return strings.Join(names[:4], "、") + "等"
	}
	return strings.Join(names, "、")
}

// storageKeyOf 把顶层目录名映射到桶；**认不得的一律算「文件目录」**
// （「文件目录」的定义就是"除那三个之外的全部"，所以兜底是对的，不是猜）。
func storageKeyOf(dirName string) string {
	for key, dir := range storageOwnDirs {
		if dirName == dir {
			return key
		}
	}
	return storageKeyFiles
}

// storageHealth 判该存储**自身**是否可用。
//
// 判据全部复用既有能力，不另起一套（"同一件事两个入口就是事故"）：
//   - 业务库：试查一次（与 HealthCheck 同一手法）
//   - 审计链：校验哈希链（经 auditChainHealth，与 HealthCheck **共用同一份实现**）
//   - 向量库 / 文件目录：目录在且读得动
func (s *systemServer) storageHealth(ctx context.Context, key, root string) (bool, string) {
	switch key {
	case storageKeyBusiness:
		if _, err := s.deps.Store.Reader().QueryContext(ctx, `SELECT 1`); err != nil {
			return false, "业务库读不了：" + err.Error()
		}
		return true, ""
	case storageKeyAudit:
		ok, detail, _ := s.auditChainHealth(ctx)
		if !ok {
			return false, "审计链校验未通过：" + detail
		}
		return true, ""
	case storageKeyVector:
		if !dirReadable(filepath.Join(root, storageOwnDirs[key])) {
			return false, "向量库目录不存在或读不了（尚未建立向量索引）"
		}
		return true, ""
	case storageKeyFiles:
		if !dirReadable(root) {
			return false, "数据目录不存在或读不了"
		}
		return true, ""
	}
	// 走不到：storageKeys 与上面的分支一一对应，有单测钉着。
	return false, "未知存储代号：" + key
}

// dirReadable 判目录**在且读得动**。
//
// 只 `os.Open` 成功不足以说明读得动（目录打开后仍需能列目录项），
// 所以再 `Readdirnames(1)` 一次；空目录返回 io.EOF，那也是读得动。
func dirReadable(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer func() { _ = f.Close() }()
	_, err = f.Readdirnames(1)
	return err == nil || errors.Is(err, io.EOF)
}

// entrySize 求一个顶层目录项占用的字节数。
func entrySize(path string, d fs.DirEntry) (int64, error) {
	if d.IsDir() {
		return dirSize(path)
	}
	info, err := d.Info()
	if err != nil {
		return 0, err
	}
	return info.Size(), nil
}

// dirSize 累加一棵子树的**文件**字节数（目录项本身不计）。
//
// ⚠️ 读不动就返回错误，**不返回半截数** —— 调用方据此把该桶标成"量不到"，
// 界面显示「—」。返回一个偏小的数会让使用者以为"占用很小"（比不显示更糟）。
func dirSize(path string) (int64, error) {
	var total int64
	err := filepath.WalkDir(path, func(_ string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			return nil
		}
		info, ierr := d.Info()
		if ierr != nil {
			return ierr
		}
		total += info.Size()
		return nil
	})
	if err != nil {
		return 0, fmt.Errorf("%s：%w", filepath.Base(path), err)
	}
	return total, nil
}
