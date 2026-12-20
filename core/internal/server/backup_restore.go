package server

import (
	"archive/zip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// 「备份与恢复」（★ 2026-10-25 接真，替换此前"两个 RPC 只回 NotImplemented"
// 的诚实占位 —— 界面上"尚未启用"的口径同批撤掉）。
//
// 三条硬边界：
//  1. **备份内容**：业务库 + 审计链 + 审计密钥（+ 检查点文件，可选）。
//     向量库**有意不含** —— 它可由文档重建，备它白多几百兆；报告 / 证据等
//     大文件有意不含（体积大头，等所有者表态再加）。含什么不含什么界面
//     副标题写明，不让"备份"看起来比实际覆盖面大。
//  2. **恢复是两段式**：RPC 只做"验包 + 暂存"（RestoreData），真正的文件
//     替换发生在**下一次核心启动、开任何库之前**（ApplyPendingRestore，
//     main.go 在单实例锁之后调用）。运行中热换库文件会撞上"内存里的旧
//     密钥 / 已打开的旧连接"，恢复这种事正确性优先。
//  3. **只认文件名不认路径**：恢复 / 删除都只接受 `backups/` 目录内的
//     `backup-*.zip` 文件名 —— 恢复会整体覆盖库文件，收任意路径等于给
//     "覆盖任意文件"开门，一律拒绝。

const (
	backupDirName = "backups"
	// backupBusinessFile 等三个是备份包成员的固定名（包内扁平布局，不带子目录）。
	backupBusinessFile = "sagept.db"
	backupAuditFile    = "audit.db"
	backupKeyFile      = "audit.key"
	backupManifestFile = "manifest.json"
	pendingRestoreDir  = "pending_restore"
	manifestVersion    = 1
)

// backupKeepCount 是保留份数策略（产品定义，P1-③ 拍板：先固定 10 份，
// 超过自动删最旧；不做设置项）。var 仅为测试可调。
var backupKeepCount = 10

// backupNameRE 同时是"生成名"与"只认的名"的唯一口径：
// backup-<UTC时间戳>.zip（同秒撞名时加 -2、-3 后缀，见 backupName）。
var backupNameRE = regexp.MustCompile(`^backup-(\d{8}T\d{6})Z(?:-(\d+))?\.zip$`)

// ---------------------------------------------------------------- 备份

// BackupData 备份业务库 + 审计链 + 审计密钥，流式回报进度。
//
// req.DestDir **有意忽略**：产物恒写 `<数据根>/backups/`（界面按 target 展示），
// 收外部路径等于给"写到任意位置"开门。
// 失败也走**一帧 done 帧带错误**（不中断流不装死），且记 backup_failed 审计。
func (s *systemServer) BackupData(req *pb.BackupDataRequest, stream pb.SystemService_BackupDataServer) error {
	ctx := stream.Context()
	name, size, err := s.createBackup(ctx, func(percent int32, current string) {
		_ = stream.Send(&pb.BackupDataProgress{Percent: percent, Current: current})
	})
	if err != nil {
		_, _ = s.deps.Audit.Append(ctx, audit.Record{
			EventType: "backup_failed", Actor: "user", Source: "ui", Detail: err.Error(),
		})
		return stream.Send(&pb.BackupDataProgress{
			Done: true, Status: ToPB(status.Internal("%v", err)),
		})
	}
	_, _ = s.deps.Audit.Append(ctx, audit.Record{
		EventType: "backup_created", Actor: "user", Source: "ui",
		Target: name, Detail: fmt.Sprintf("%d 字节", size),
	})
	return stream.Send(&pb.BackupDataProgress{
		Percent: 100, Done: true, Path: filepath.Join(backupDirName, name), Status: OK(),
	})
}

// backupProgress 是备份过程的进度回调（nil 安全）。
type backupProgress func(percent int32, current string)

// createBackup 产出一个备份 zip，返回 (文件名, 字节数)。
// 产物先写 .part 再改名，列表（按 backupNameRE 过滤）永远看不到半个包。
// protect 透传给修剪（见 pruneBackups）—— 恢复流程用它护住正在恢复的那份。
func (s *systemServer) createBackup(ctx context.Context, notify backupProgress, protect ...string) (string, int64, error) {
	root := s.deps.Cfg.DataRoot
	dir := filepath.Join(root, backupDirName)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", 0, fmt.Errorf("创建备份目录失败：%w", err)
	}
	name := backupName(dir, time.Now().UTC())
	final := filepath.Join(dir, name)

	tmpDir, err := os.MkdirTemp(filepath.Join(root, "runtime"), "backup-")
	if err != nil {
		return "", 0, fmt.Errorf("创建备份暂存目录失败：%w", err)
	}
	defer func() { _ = os.RemoveAll(tmpDir) }()

	step := func(percent int32, current string) {
		if notify != nil {
			notify(percent, current)
		}
	}

	step(10, "业务库")
	if err := s.deps.Store.BackupInto(ctx, filepath.Join(tmpDir, backupBusinessFile)); err != nil {
		return "", 0, fmt.Errorf("备份业务库失败：%w", err)
	}
	step(40, "审计链")
	if err := s.deps.Audit.BackupInto(ctx, filepath.Join(tmpDir, backupAuditFile)); err != nil {
		return "", 0, fmt.Errorf("备份审计链失败：%w", err)
	}
	step(70, "审计密钥与检查点")
	if err := copyFile(filepath.Join(root, "runtime", "audit.key"),
		filepath.Join(tmpDir, backupKeyFile), 0o600); err != nil {
		return "", 0, fmt.Errorf("备份审计密钥失败：%w", err)
	}
	// 检查点是**可选成员**：还没写过（新库）就不带，不算失败。
	_ = copyFile(filepath.Join(root, "audit", audit.DefaultCheckpointName),
		filepath.Join(tmpDir, audit.DefaultCheckpointName), 0o600)

	step(90, "打包")
	if err := writeBackupZip(tmpDir, final); err != nil {
		return "", 0, fmt.Errorf("打包备份文件失败：%w", err)
	}
	info, err := os.Stat(final)
	if err != nil {
		return "", 0, fmt.Errorf("确认备份产物失败：%w", err)
	}
	pruneBackups(dir, protect...)
	return name, info.Size(), nil
}

// backupName 生成备份文件名；同一秒内第二次备份靠 -2 / -3 后缀区分。
func backupName(dir string, t time.Time) string {
	base := "backup-" + t.Format("20060102T150405") + "Z"
	name := base + ".zip"
	for i := 2; ; i++ {
		if _, err := os.Lstat(filepath.Join(dir, name)); errors.Is(err, fs.ErrNotExist) {
			return name
		}
		name = fmt.Sprintf("%s-%d.zip", base, i)
	}
}

// writeBackupZip 把暂存目录打成 zip：先写 manifest.json（逐成员 sha256），
// 再整体压缩到 <dest>.part，最后改名 —— 列表永远看不到半个包。
func writeBackupZip(srcDir, dest string) error {
	members := []string{backupBusinessFile, backupAuditFile, backupKeyFile, audit.DefaultCheckpointName}
	manifest := backupManifest{
		Version: manifestVersion, CreatedAt: time.Now().UTC().Format(time.RFC3339), App: "sagept",
	}
	for _, m := range members {
		rec, err := fileRecord(filepath.Join(srcDir, m))
		if err != nil {
			if errors.Is(err, fs.ErrNotExist) && m == audit.DefaultCheckpointName {
				continue // 可选成员
			}
			return err
		}
		manifest.Files = append(manifest.Files, rec)
	}
	raw, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(srcDir, backupManifestFile), raw, 0o600); err != nil {
		return err
	}

	part := dest + ".part"
	f, err := os.OpenFile(part, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	zw := zip.NewWriter(f)
	for _, m := range append([]string{backupManifestFile}, members...) {
		// 可选成员（检查点）不存在就跳过 —— 与 manifest 的登记口径一致。
		if _, err := os.Lstat(filepath.Join(srcDir, m)); err != nil {
			if errors.Is(err, fs.ErrNotExist) && m == audit.DefaultCheckpointName {
				continue
			}
			_ = zw.Close()
			_ = f.Close()
			_ = os.Remove(part)
			return err
		}
		if err := zipAddFile(zw, filepath.Join(srcDir, m), m); err != nil {
			_ = zw.Close()
			_ = f.Close()
			_ = os.Remove(part)
			return err
		}
	}
	if err := zw.Close(); err != nil {
		_ = f.Close()
		_ = os.Remove(part)
		return err
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(part)
		return err
	}
	return os.Rename(part, dest)
}

// zipAddFile 把一个本地文件作为一个扁平 zip 成员写入。
func zipAddFile(zw *zip.Writer, path, name string) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	hdr := &zip.FileHeader{Name: name, Method: zip.Deflate}
	hdr.SetMode(0o600)
	w, err := zw.CreateHeader(hdr)
	if err != nil {
		return err
	}
	_, err = w.Write(data)
	return err
}

type backupManifest struct {
	Version   int             `json:"version"`
	CreatedAt string          `json:"created_at"`
	App       string          `json:"app"`
	Files     []backupFileRec `json:"files"`
}

type backupFileRec struct {
	Name   string `json:"name"`
	Bytes  int64  `json:"bytes"`
	SHA256 string `json:"sha256"`
}

// fileRecord 算一个文件的字节数与 sha256（manifest 的行）。
func fileRecord(path string) (backupFileRec, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return backupFileRec{}, err
	}
	sum := sha256.Sum256(data)
	return backupFileRec{
		Name:   filepath.Base(path),
		Bytes:  int64(len(data)),
		SHA256: hex.EncodeToString(sum[:]),
	}, nil
}

// copyFile 小文件直拷（密钥 / 检查点，都在 KB 量级）。
func copyFile(src, dest string, mode fs.FileMode) error {
	data, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	return os.WriteFile(dest, data, mode)
}

// pruneBackups 按保留份数删最旧（文件名即时间戳，字典序 = 时间序）。
// protect 里的名字**永不删** —— 恢复流程用它护住"正在恢复的那份"：恢复前
// 自动备份会把总数顶过保留线，而被恢复的往往正是最旧那份，删了就是
// 恢复失败且还原点永久丢失（10-27 bug 审查 #2）。护住的不占保留名额，
// 超线份数从非保护的最旧开始删；一个都删不动就全留着（下轮再试），
// 不让修剪失败拖垮备份本身。
func pruneBackups(dir string, protect ...string) {
	skip := make(map[string]bool, len(protect))
	for _, p := range protect {
		skip[p] = true
	}
	names := listBackupNames(dir) // 新的在前
	excess := len(names) - backupKeepCount
	for i := len(names) - 1; i >= 0 && excess > 0; i-- {
		if skip[names[i]] {
			continue
		}
		_ = os.Remove(filepath.Join(dir, names[i]))
		excess--
	}
}

// listBackupNames 列出目录里**认得出**的备份名，新的在前。
// 排序按（时间戳，同秒序号）双键：同秒的 -2 / -3 后缀是"更晚创建"，
// 纯字典序会把 -2 排成更旧（'-' < '.'）—— 修剪顶满时就会误删刚生成的
// 同秒备份（恢复保护测试当场复现过），所以这里必须显式拆键。
func listBackupNames(dir string) []string {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	var names []string
	for _, e := range entries {
		if !e.IsDir() && backupNameRE.MatchString(e.Name()) {
			names = append(names, e.Name())
		}
	}
	sort.Slice(names, func(i, j int) bool {
		ti, si := backupSortKey(names[i])
		tj, sj := backupSortKey(names[j])
		if ti != tj {
			return ti > tj
		}
		return si > sj
	})
	return names
}

// backupSortKey 把备份名折成 (时间戳, 同秒序号) 排序键；认不出的名字
// 原样返回（都排一边，顺序不重要 —— 反正列表也不展示它们）。
func backupSortKey(name string) (string, int) {
	m := backupNameRE.FindStringSubmatch(name)
	if m == nil {
		return name, 0
	}
	seq := 1
	if m[2] != "" {
		if n, err := strconv.Atoi(m[2]); err == nil {
			seq = n
		}
	}
	return m[1], seq
}

// ---------------------------------------------------------------- 清单与删除

// ListBackups 回备份目录的实况。目录不存在 = 还没有备份（空列表，不是错误）。
func (s *systemServer) ListBackups(
	ctx context.Context, _ *pb.ListBackupsRequest,
) (*pb.ListBackupsResponse, error) {
	dir := filepath.Join(s.deps.Cfg.DataRoot, backupDirName)
	items := make([]*pb.BackupFile, 0, 8)
	for _, name := range listBackupNames(dir) {
		info, err := os.Stat(filepath.Join(dir, name))
		if err != nil {
			continue // 刚被并发删掉的：不列（下次列表自然就没了）
		}
		items = append(items, &pb.BackupFile{
			Name: name, Bytes: info.Size(), CreatedAt: backupCreatedAt(name, info),
		})
	}
	return &pb.ListBackupsResponse{
		Items: items, Target: backupDirName + "/", Kept: int32(backupKeepCount), Status: OK(),
	}, nil
}

// backupCreatedAt 取备份的创建时间：**文件名里的 UTC 时间戳是唯一真相**
// （mtime 会因拷贝 / 移动漂移）；解析不出才退 mtime 并如实降级。
func backupCreatedAt(name string, info fs.FileInfo) string {
	if m := backupNameRE.FindStringSubmatch(name); m != nil {
		if t, err := time.Parse("20060102T150405", m[1]); err == nil {
			return t.UTC().Format(time.RFC3339)
		}
	}
	return info.ModTime().UTC().Format(time.RFC3339)
}

// DeleteBackup 删一个备份文件（记审计）。
func (s *systemServer) DeleteBackup(
	ctx context.Context, req *pb.DeleteBackupRequest,
) (*pb.DeleteBackupResponse, error) {
	name := strings.TrimSpace(req.GetName())
	if !backupNameRE.MatchString(name) {
		return &pb.DeleteBackupResponse{Status: ToPB(status.InvalidArgument(
			"备份文件名不合法：%q —— 只认 backups/ 目录内的 backup-*.zip", name))}, nil
	}
	err := os.Remove(filepath.Join(s.deps.Cfg.DataRoot, backupDirName, name))
	if errors.Is(err, fs.ErrNotExist) {
		return &pb.DeleteBackupResponse{Status: ToPB(status.NotFound(
			"备份不存在（或已被删除）：%s", name))}, nil
	}
	if err != nil {
		return &pb.DeleteBackupResponse{Status: ToPB(status.Internal(
			"删除备份文件失败：%v", err))}, nil
	}
	_, _ = s.deps.Audit.Append(ctx, audit.Record{
		EventType: "backup_deleted", Actor: "user", Source: "ui", Target: name,
	})
	return &pb.DeleteBackupResponse{Status: OK()}, nil
}

// ---------------------------------------------------------------- 恢复（暂存半场）

// RestoreData 验包 + 暂存，**不热生效**（见文件头第 2 条边界）。
// 流程：参数校验 → 拒叠加 → 恢复前自动备份当前数据（后悔药）→
// 验包（逐成员 sha256 + 审计链全量校验 + 业务库完整性）→ 暂存。
// 任何一步失败都不留半截现场（暂存目录清掉）。
func (s *systemServer) RestoreData(
	ctx context.Context, req *pb.RestoreDataRequest,
) (*pb.RestoreDataResponse, error) {
	reject := func(e *status.Error) (*pb.RestoreDataResponse, error) {
		return &pb.RestoreDataResponse{Status: ToPB(e)}, nil
	}
	name := strings.TrimSpace(req.GetBackupPath())
	if name == "" {
		return reject(status.InvalidArgument("未指定要恢复的备份文件"))
	}
	if !backupNameRE.MatchString(name) {
		return reject(status.InvalidArgument(
			"备份文件名不合法：%q —— 只接受 backups/ 目录内的 backup-*.zip 文件名", name))
	}
	root := s.deps.Cfg.DataRoot
	src := filepath.Join(root, backupDirName, name)
	if _, err := os.Lstat(src); err != nil {
		return reject(status.NotFound("备份不存在（或已被删除）：%s", name))
	}
	pending := filepath.Join(root, "runtime", pendingRestoreDir)
	if _, err := os.Lstat(pending); err == nil {
		return reject(status.Conflict(
			"已有一个待生效的恢复（重启应用后生效）—— 生效前不能再叠加一个新的"))
	}

	// 后悔药：先把**当前**数据备一份。失败就不恢复（没有退路的恢复不做）。
	// protect=name：这次自动备份触发的修剪**绝不能**删掉正在恢复的这份 ——
	// 目录顶满保留线时被恢复的往往正是最旧那份，删了 = 恢复失败且还原点
	// 永久丢失（10-27 bug 审查 #2）。
	preName, _, err := s.createBackup(ctx, nil, name)
	if err != nil {
		return reject(status.Internal("恢复前自动备份当前数据失败：%v", err))
	}

	if err := stageRestore(ctx, root, src, name, preName); err != nil {
		_ = os.RemoveAll(pending) // 不留半截现场
		var se *status.Error
		if errors.As(err, &se) {
			return reject(se)
		}
		return reject(status.Internal("恢复暂存失败：%v", err))
	}
	_, _ = s.deps.Audit.Append(ctx, audit.Record{
		EventType: "restore_staged", Actor: "user", Source: "ui", Target: name,
		Detail: "恢复前自动备份 " + preName,
	})
	return &pb.RestoreDataResponse{
		Status: OK(), Staged: true, RestartRequired: true,
		Message:   "备份已通过校验并暂存，重启应用后生效。",
		PreBackup: preName,
	}, nil
}

// stageRestore 验包并把成员落到 runtime/pending_restore/。
// 校验三道，缺一不可：① zip 成员与 manifest 逐个对 sha256（防传输损坏）；
// ② 备份里的审计链用**备份里的密钥**全量校验通过（防备份本身已是坏的）；
// ③ 备份里的业务库 PRAGMA integrity_check 通过。
func stageRestore(ctx context.Context, root, src, name, preBackup string) error {
	tmpDir, err := os.MkdirTemp(filepath.Join(root, "runtime"), "restore-verify-")
	if err != nil {
		return fmt.Errorf("创建校验暂存目录失败：%w", err)
	}
	defer func() { _ = os.RemoveAll(tmpDir) }()

	zr, err := zip.OpenReader(src)
	if err != nil {
		return status.InvalidArgument("备份文件打不开（不是有效的备份包）：%v", err)
	}
	defer func() { _ = zr.Close() }()

	allowed := map[string]bool{
		backupBusinessFile: true, backupAuditFile: true, backupKeyFile: true,
		audit.DefaultCheckpointName: true, backupManifestFile: true,
	}
	var manifest backupManifest
	for _, zf := range zr.File {
		if strings.Contains(zf.Name, "/") || strings.Contains(zf.Name, "\\") || !allowed[zf.Name] {
			return status.InvalidArgument("备份包里出现了不该有的成员 %q —— 拒绝恢复", zf.Name)
		}
		data, err := readZipFile(zf)
		if err != nil {
			return status.InvalidArgument("备份包成员 %s 读不出来：%v", zf.Name, err)
		}
		if err := os.WriteFile(filepath.Join(tmpDir, zf.Name), data, 0o600); err != nil {
			return fmt.Errorf("展开备份成员 %s 失败：%w", zf.Name, err)
		}
		if zf.Name == backupManifestFile {
			if err := json.Unmarshal(data, &manifest); err != nil {
				return status.InvalidArgument("备份清单（manifest）解析失败：%v", err)
			}
		}
	}
	if manifest.Version != manifestVersion {
		return status.InvalidArgument("备份清单版本不认识（%d）—— 拒绝恢复", manifest.Version)
	}
	byName := map[string]backupFileRec{}
	for _, rec := range manifest.Files {
		byName[rec.Name] = rec
	}
	for _, required := range []string{backupBusinessFile, backupAuditFile, backupKeyFile} {
		rec, ok := byName[required]
		if !ok {
			return status.InvalidArgument("备份包缺必需成员 %s —— 不是一份完整备份", required)
		}
		data, err := os.ReadFile(filepath.Join(tmpDir, required))
		if err != nil {
			return status.InvalidArgument("备份成员 %s 读不回来：%v", required, err)
		}
		sum := sha256.Sum256(data)
		if got := hex.EncodeToString(sum[:]); got != rec.SHA256 {
			return status.InvalidArgument(
				"备份成员 %s 与清单哈希不一致（包已损坏或被篡改）—— 拒绝恢复", required)
		}
	}
	// ② 备份里的审计链用**备份里的密钥**全量校验（新开一个只验一次的 Log：
	//    不带检查点路径 = 不写旁证、不碰现场）。
	key, err := os.ReadFile(filepath.Join(tmpDir, backupKeyFile))
	if err != nil || len(key) != 32 {
		return status.InvalidArgument("备份里的审计密钥不是有效的 32 字节密钥 —— 拒绝恢复")
	}
	{
		// ② 备份里的审计链用**备份里的密钥**全量校验（新开一个只验一次的 Log：
		//    不带检查点路径 = 不写旁证、不碰现场）。
		vlog, err := audit.Open(ctx, audit.Options{
			Path: filepath.Join(tmpDir, backupAuditFile), Key: key,
		})
		if err != nil {
			return status.InvalidArgument("备份里的审计链打不开：%v", err)
		}
		verify, verr := vlog.VerifyChain(ctx, 1)
		_ = vlog.Close()
		if verr != nil {
			return status.InvalidArgument("备份里的审计链校验出错：%v", verr)
		}
		if verify.State != audit.StateValid {
			return status.InvalidArgument("备份里的审计链校验未通过（%s）：%s —— 拒绝恢复",
				verify.State, verify.Detail)
		}
		// ③ 业务库完整性。
		biz, err := storage.Open(filepath.Join(tmpDir, backupBusinessFile), storage.Options{})
		if err != nil {
			return status.InvalidArgument("备份里的业务库打不开：%v", err)
		}
		var integrity string
		ierr := biz.Reader().QueryRowContext(ctx, `PRAGMA integrity_check`).Scan(&integrity)
		_ = biz.Close()
		if ierr != nil || integrity != "ok" {
			return status.InvalidArgument("备份里的业务库完整性校验未通过（%s）—— 拒绝恢复", integrity)
		}
	}

	// 校验全过 → 落暂存（核心下次启动、开库之前应用，见 ApplyPendingRestore）。
	pending := filepath.Join(root, "runtime", pendingRestoreDir)
	if err := os.MkdirAll(pending, 0o700); err != nil {
		return fmt.Errorf("创建恢复暂存目录失败：%w", err)
	}
	for _, m := range []string{backupBusinessFile, backupAuditFile, backupKeyFile, audit.DefaultCheckpointName} {
		from := filepath.Join(tmpDir, m)
		if _, err := os.Lstat(from); err != nil {
			if m == audit.DefaultCheckpointName {
				continue // 可选成员
			}
			return fmt.Errorf("暂存恢复缺成员 %s：%w", m, err)
		}
		if err := os.Rename(from, filepath.Join(pending, m)); err != nil {
			return fmt.Errorf("暂存恢复成员 %s 失败：%w", m, err)
		}
	}
	meta, _ := json.MarshalIndent(map[string]string{
		"source": name, "pre_backup": preBackup,
		"staged_at": time.Now().UTC().Format(time.RFC3339),
	}, "", "  ")
	return os.WriteFile(filepath.Join(pending, "restore_meta.json"), meta, 0o600)
}

// readZipFile 读一个 zip 成员的全部字节（成员都在 MB 量级以内，直读）。
func readZipFile(zf *zip.File) ([]byte, error) {
	rc, err := zf.Open()
	if err != nil {
		return nil, err
	}
	defer func() { _ = rc.Close() }()
	return io.ReadAll(rc)
}

// ---------------------------------------------------------------- 恢复（生效半场）

// ApplyPendingRestore 应用待生效的恢复：把 runtime/pending_restore/ 里的
// 库文件换到正式位置。**必须由 main 在单实例锁之后、开任何库之前调用** ——
// 运行中换文件会撞上内存里的旧密钥与已打开的旧连接。
//
// ⚠️ 必须同时清掉两库的 WAL / SHM：不清的话，旧的 WAL 会把旧页"复活"，
// 恢复等于没发生（这是恢复类功能最经典的翻车点）。当前数据的安全网 =
// 暂存时做的"恢复前自动备份"，这里不再另备。
//
// 元数据读不出来时**保留现场并报错**（宁可起不来让找人看，也不盲目动数据）。
func ApplyPendingRestore(root string) (bool, string, error) {
	pending := filepath.Join(root, "runtime", pendingRestoreDir)
	if _, err := os.Lstat(pending); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return false, "", nil
		}
		return false, "", fmt.Errorf("检查待生效恢复失败：%w", err)
	}
	raw, err := os.ReadFile(filepath.Join(pending, "restore_meta.json"))
	if err != nil {
		return false, "", fmt.Errorf("待生效恢复的元数据读不出来（现场保留在 %s）：%w", pending, err)
	}
	var meta struct {
		Source    string `json:"source"`
		PreBackup string `json:"pre_backup"`
		StagedAt  string `json:"staged_at"`
	}
	if err := json.Unmarshal(raw, &meta); err != nil {
		return false, "", fmt.Errorf("待生效恢复的元数据解析失败（现场保留在 %s）：%w", pending, err)
	}
	for _, required := range []string{backupBusinessFile, backupAuditFile, backupKeyFile} {
		if _, err := os.Lstat(filepath.Join(pending, required)); err != nil {
			return false, "", fmt.Errorf("待生效恢复缺文件 %s（现场保留）：%w", required, err)
		}
	}

	// 清 WAL / SHM（见函数头 ⚠️）：不清的话，旧的 WAL 会把旧页"复活"。
	for _, rel := range []string{
		filepath.Join("database", backupBusinessFile+"-wal"),
		filepath.Join("database", backupBusinessFile+"-shm"),
		filepath.Join("audit", backupAuditFile+"-wal"),
		filepath.Join("audit", backupAuditFile+"-shm"),
	} {
		_ = os.Remove(filepath.Join(root, rel))
	}
	// 再整体换文件。三个成员各归各的正式位置。
	targets := map[string]string{
		backupBusinessFile: filepath.Join("database", backupBusinessFile),
		backupAuditFile:    filepath.Join("audit", backupAuditFile),
		backupKeyFile:      filepath.Join("runtime", backupKeyFile),
	}
	for _, m := range []string{backupBusinessFile, backupAuditFile, backupKeyFile} {
		if err := os.Rename(filepath.Join(pending, m), filepath.Join(root, targets[m])); err != nil {
			return false, "", fmt.Errorf("应用恢复成员 %s 失败：%w", m, err)
		}
	}
	// 检查点：备份带了就一起换（库与旁证同一时刻）；备份没带就保留现状
	// （检查点只承载密钥指纹旁证，密钥已随备份恢复，口径一致）。
	if _, err := os.Lstat(filepath.Join(pending, audit.DefaultCheckpointName)); err == nil {
		_ = os.Rename(filepath.Join(pending, audit.DefaultCheckpointName),
			filepath.Join(root, "audit", audit.DefaultCheckpointName))
	}
	_ = os.RemoveAll(pending)
	detail := fmt.Sprintf("来源 %s；恢复前自动备份 %s（暂存于 %s）",
		meta.Source, meta.PreBackup, meta.StagedAt)
	return true, detail, nil
}

// s_backupDirOf 是 backupName 撞名检查用的目录定位（与 createBackup 同根）。
// 独立成函数只为让 backupName 不必背着 systemServer 接收者。
func s_backupDirOf(_ time.Time) string { return backupDirName }
