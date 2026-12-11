package server

import (
	"archive/zip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
)

// ---------------------------------------------------------------- 备份

// 备份产物必须**当场可验**：zip 成员齐全、manifest 哈希逐个对得上、
// 审计链用包里的密钥校验通过。备份出来自己都验不了的东西不配叫备份。
func TestBackupDataCreatesVerifiableZip(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	stream, err := pb.NewSystemServiceClient(conn).BackupData(ctx, &pb.BackupDataRequest{})
	if err != nil {
		t.Fatal(err)
	}
	var final *pb.BackupDataProgress
	for {
		frame, rerr := stream.Recv()
		if rerr != nil {
			t.Fatalf("备份流提前断开：%v", rerr)
		}
		if frame.GetDone() {
			final = frame
			break
		}
	}
	if code := final.GetStatus().GetCode(); code != "" {
		t.Fatalf("备份不应带错误码，实际 %q（%s）", code, final.GetStatus().GetMessage())
	}
	zipPath := filepath.Join(h.deps.Cfg.DataRoot, final.GetPath())
	info, err := os.Stat(zipPath)
	if err != nil {
		t.Fatalf("备份产物应存在：%v", err)
	}
	if !strings.HasPrefix(filepath.Base(zipPath), "backup-") {
		t.Fatalf("产物名应形如 backup-*.zip，实际 %q", filepath.Base(zipPath))
	}

	zr, err := zip.OpenReader(zipPath)
	if err != nil {
		t.Fatalf("产物应是一个有效 zip：%v", err)
	}
	defer func() { _ = zr.Close() }()
	members := map[string][]byte{}
	for _, zf := range zr.File {
		rc, rerr := zf.Open()
		if rerr != nil {
			t.Fatal(rerr)
		}
		data, _ := io.ReadAll(rc)
		_ = rc.Close()
		members[zf.Name] = data
	}
	for _, required := range []string{"sagept.db", "audit.db", "audit.key", "manifest.json"} {
		if _, ok := members[required]; !ok {
			t.Fatalf("备份包缺成员 %s（实有 %d 个成员）", required, len(members))
		}
	}
	var manifest backupManifest
	if err := json.Unmarshal(members["manifest.json"], &manifest); err != nil {
		t.Fatalf("manifest 应可解析：%v", err)
	}
	if manifest.Version != manifestVersion || len(manifest.Files) < 3 {
		t.Fatalf("manifest 应为版本 %d 且逐成员登记，实际 %+v", manifestVersion, manifest)
	}
	// 审计链用**包里的密钥**必须校验通过 —— 这正是恢复时验包的同一道判据。
	vlog, err := audit.Open(ctx, audit.Options{
		Path: writeTempFrom(t, members["audit.db"]),
		Key:  members["audit.key"],
	})
	if err != nil {
		t.Fatalf("包内审计库应打得开：%v", err)
	}
	verify, verr := vlog.VerifyChain(ctx, 1)
	_ = vlog.Close()
	if verr != nil || verify.State != audit.StateValid {
		t.Fatalf("包内审计链应 VALID，实际 %s（%v / %s）", verify.State, verr, verify.Detail)
	}
	_ = info
}

// 保留份数策略：超过 backupKeepCount 份自动删最旧（文件名即时间序）。
func TestBackupPrunesOldestBeyondKeep(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	dir := filepath.Join(h.deps.Cfg.DataRoot, backupDirName)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}

	old := backupKeepCount
	backupKeepCount = 3
	defer func() { backupKeepCount = old }()

	// 手工放三个"更老"的备份（名字合法、内容随便 —— 修剪只看名字）。
	// 三个 + 本次 1 个 = 4 > 3 → 最旧的 20200101 必须被修剪。
	for _, name := range []string{
		"backup-20200101T000000Z.zip", "backup-20200102T000000Z.zip", "backup-20200103T000000Z.zip",
	} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("old"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	stream, err := pb.NewSystemServiceClient(conn).BackupData(ctx, &pb.BackupDataRequest{})
	if err != nil {
		t.Fatal(err)
	}
	for {
		frame, rerr := stream.Recv()
		if rerr != nil {
			t.Fatal(rerr)
		}
		if frame.GetDone() {
			break
		}
	}
	names := listBackupNames(dir)
	if len(names) != backupKeepCount {
		t.Fatalf("修剪后应剩 %d 份，实际 %d（%v）", backupKeepCount, len(names), names)
	}
	if _, err := os.Lstat(filepath.Join(dir, "backup-20200101T000000Z.zip")); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("最旧的一份应已被修剪")
	}
}

// 修剪的保护名单：被点名的文件**永不删**，超线份数从非保护的最旧开始删。
// 恢复流程靠它护住"正在恢复的那份"（10-27 bug 审查 #2）。
func TestPruneBackupsSkipsProtected(t *testing.T) {
	dir := t.TempDir()
	old := backupKeepCount
	backupKeepCount = 3
	defer func() { backupKeepCount = old }()

	names := []string{
		"backup-20200101T000000Z.zip", // 最旧且被保护 —— 模拟"正在恢复的那份"
		"backup-20200102T000000Z.zip",
		"backup-20200103T000000Z.zip",
		"backup-20200104T000000Z.zip",
		"backup-20200105T000000Z.zip",
	}
	for _, name := range names {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	// 5 份 / 保留 3 → 超线 2 份：删 02、03，被保护的 01 一根汗毛不动。
	pruneBackups(dir, "backup-20200101T000000Z.zip")

	for _, name := range names {
		_, err := os.Lstat(filepath.Join(dir, name))
		exists := !errors.Is(err, fs.ErrNotExist)
		want := name != "backup-20200102T000000Z.zip" && name != "backup-20200103T000000Z.zip"
		if exists != want {
			t.Fatalf("%s 应存在=%v，实际=%v", name, want, exists)
		}
	}
	if got := listBackupNames(dir); len(got) != 3 {
		t.Fatalf("修剪后应剩 3 份（保护的不占名额），实际 %d（%v）", len(got), got)
	}
}

// ---------------------------------------------------------------- 恢复

// 两段式恢复全流程：备份 → 继续写新数据 → 暂存恢复（含恢复前自动备份）→
// 重启语义（ApplyPendingRestore）→ 旧数据回来、新数据消失、审计链可用且能继续追加。
func TestRestoreStagesThenAppliesOnBoot(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	sys := pb.NewSystemServiceClient(conn)
	root := h.deps.Cfg.DataRoot

	countProjects := func() int64 {
		st, err := storage.Open(filepath.Join(root, "database", "sagept.db"), storage.Options{})
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = st.Close() }()
		var n int64
		if err := st.Reader().QueryRowContext(ctx, `SELECT COUNT(*) FROM projects`).Scan(&n); err != nil {
			t.Fatal(err)
		}
		return n
	}

	proj := pb.NewProjectServiceClient(conn)
	if _, err := proj.CreateProject(ctx, &pb.CreateProjectRequest{
		Name: "恢复前A", Description: "备份点", RoeLevel: "standard",
	}); err != nil {
		t.Fatal(err)
	}
	before := countProjects()

	name := backupOnce(t, sys)

	// 备份点之后的新数据 —— 恢复生效后必须消失。
	if _, err := proj.CreateProject(ctx, &pb.CreateProjectRequest{
		Name: "备份后B", Description: "将被回滚", RoeLevel: "standard",
	}); err != nil {
		t.Fatal(err)
	}
	if countProjects() != before+1 {
		t.Fatal("前置：备份后应多出一个项目")
	}

	resp, err := sys.RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: name})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("恢复暂存不应带错误码，实际 %q（%s）", code, resp.GetStatus().GetMessage())
	}
	if !resp.GetStaged() || !resp.GetRestartRequired() || resp.GetPreBackup() == "" {
		t.Fatalf("应 staged + 要求重启 + 带恢复前自动备份，实际 %+v", resp)
	}
	// 恢复前自动备份是**真的存在**的文件，不是一句安抚话。
	if _, err := os.Lstat(filepath.Join(root, backupDirName, resp.GetPreBackup())); err != nil {
		t.Fatalf("恢复前自动备份应真实存在：%v", err)
	}

	applied, detail, aerr := ApplyPendingRestore(root)
	if aerr != nil || !applied {
		t.Fatalf("重启语义应生效，实际 applied=%v err=%v", applied, aerr)
	}
	if detail == "" || !strings.Contains(detail, name) {
		t.Fatalf("生效明细应带来源名，实际 %q", detail)
	}
	if _, err := os.Lstat(filepath.Join(root, "runtime", pendingRestoreDir)); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("生效后暂存目录应已清掉")
	}

	// 旧数据回来、新数据消失。
	if got := countProjects(); got != before {
		t.Fatalf("恢复后项目数应回到备份点（%d），实际 %d", before, got)
	}
	// 审计链用恢复后的密钥照样 VALID，且**能继续追加**（链没有断头）。
	key, err := os.ReadFile(filepath.Join(root, "runtime", "audit.key"))
	if err != nil {
		t.Fatal(err)
	}
	vlog, err := audit.Open(ctx, audit.Options{
		Path: filepath.Join(root, "audit", "audit.db"), Key: key,
	})
	if err != nil {
		t.Fatal(err)
	}
	verify, verr := vlog.VerifyChain(ctx, 1)
	if verr != nil || verify.State != audit.StateValid {
		_ = vlog.Close()
		t.Fatalf("恢复后的审计链应 VALID，实际 %s（%v / %s）", verify.State, verr, verify.Detail)
	}
	if _, err := vlog.Append(ctx, audit.Record{EventType: "e", Actor: "user", Source: "ui"}); err != nil {
		t.Fatalf("恢复后的审计链应能继续追加：%v", err)
	}
	_ = vlog.Close()
}

// 备份里的审计链被改过（manifest 哈希同步重算以绕过第一道）→ 第二道
// （链校验）必须咬住：拒绝恢复 + 不留暂存现场。
func TestRestoreRejectsTamperedBackup(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	sys := pb.NewSystemServiceClient(conn)
	root := h.deps.Cfg.DataRoot

	// 先造一条审计记录（建项目走三阶段审计）—— 篡改要"改内容"才有意义，
	// 空链怎么改都咬不住。
	if _, err := pb.NewProjectServiceClient(conn).CreateProject(ctx, &pb.CreateProjectRequest{
		Name: "篡改前", Description: "造审计", RoeLevel: "standard",
	}); err != nil {
		t.Fatal(err)
	}
	name := backupOnce(t, sys)
	tamperAuditDbInZip(t, filepath.Join(root, backupDirName, name))

	resp, err := pb.NewSystemServiceClient(conn).RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: name})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code == "" {
		t.Fatal("被篡改的备份必须被拒绝，实际返回了成功")
	}
	if resp.GetStaged() {
		t.Fatal("被篡改的备份绝不允许 staged=true")
	}
	if _, err := os.Lstat(filepath.Join(root, "runtime", pendingRestoreDir)); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("拒绝恢复时不得留下暂存现场")
	}
}

// 恢复流程必须护住"正在恢复的那份"（10-27 bug 审查 #2）：目录顶满保留线
// 时，恢复前自动备份会把总数顶过线、修剪按"删最旧"正好砍中被恢复的备份
// —— 恢复当场失败且还原点永久丢失。判据：满目录恢复**必须成功**，
// 被恢复的文件与恢复前自动备份都必须真实存在。
func TestRestoreProtectsSourceFromPrune(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	sys := pb.NewSystemServiceClient(conn)
	dir := filepath.Join(h.deps.Cfg.DataRoot, backupDirName)

	old := backupKeepCount
	backupKeepCount = 2
	defer func() { backupKeepCount = old }()

	if _, err := pb.NewProjectServiceClient(conn).CreateProject(ctx, &pb.CreateProjectRequest{
		Name: "最早备份点", Description: "要恢复的还原点", RoeLevel: "standard",
	}); err != nil {
		t.Fatal(err)
	}
	first := backupOnce(t, sys)         // 最旧的一份 —— 恢复目标
	time.Sleep(1100 * time.Millisecond) // 隔开秒级时间戳，保证 first 按名字排序就是最旧
	if _, err := pb.NewProjectServiceClient(conn).CreateProject(ctx, &pb.CreateProjectRequest{
		Name: "后来的", Description: "更晚的备份", RoeLevel: "standard",
	}); err != nil {
		t.Fatal(err)
	}
	backupOnce(t, sys) // 第二份，把目录顶到保留线（2/2）

	resp, err := sys.RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: first})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("目录已满也必须能恢复（修剪不得砍中还原点），实际 %q（%s）",
			code, resp.GetStatus().GetMessage())
	}
	if !resp.GetStaged() || resp.GetPreBackup() == "" {
		t.Fatalf("应暂存并带恢复前自动备份，实际 %+v", resp)
	}
	if _, err := os.Lstat(filepath.Join(dir, first)); err != nil {
		t.Fatalf("正在恢复的备份绝不能被修剪掉：%v", err)
	}
	if _, err := os.Lstat(filepath.Join(dir, resp.GetPreBackup())); err != nil {
		t.Fatalf("恢复前自动备份应真实存在：%v", err)
	}
}

// 已有一个待生效的恢复时，第二个恢复请求必须被拒（生效前不许叠加）。
func TestRestoreRejectsWhenPendingExists(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	sys := pb.NewSystemServiceClient(conn)

	first := backupOnce(t, sys)
	if _, err := sys.RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: first}); err != nil {
		t.Fatal(err)
	}
	resp, err := sys.RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: first})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code == "" {
		t.Fatal("叠加恢复应被拒绝")
	}
}

// 参数与边界：空名 / 路径穿越 / 不存在的文件 / 正常删除 / 重复删除。
func TestDeleteBackupAndListEdges(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	sys := pb.NewSystemServiceClient(conn)
	dir := filepath.Join(h.deps.Cfg.DataRoot, backupDirName)

	// 空清单不是错误。
	lb, err := sys.ListBackups(ctx, &pb.ListBackupsRequest{})
	if err != nil || len(lb.GetItems()) != 0 {
		t.Fatalf("新目录应回空清单，实际 err=%v items=%d", err, len(lb.GetItems()))
	}

	name := backupOnce(t, sys)
	lb, err = sys.ListBackups(ctx, &pb.ListBackupsRequest{})
	if err != nil || len(lb.GetItems()) != 1 || lb.GetItems()[0].GetName() != name {
		t.Fatalf("清单应有一项 %+v（err=%v）", lb.GetItems(), err)
	}
	if lb.GetItems()[0].GetBytes() <= 0 || lb.GetItems()[0].GetCreatedAt() == "" {
		t.Fatalf("清单项应带字节数与创建时间，实际 %+v", lb.GetItems()[0])
	}
	if lb.GetTarget() != backupDirName+"/" || lb.GetKept() != int32(backupKeepCount) {
		t.Fatalf("target/kept 应随清单回传，实际 %q/%d", lb.GetTarget(), lb.GetKept())
	}

	// 路径穿越 / 任意路径：一律拒绝（只认文件名）。
	for _, bad := range []string{"", "../evil.zip", "sub/backup-20200101T000000Z.zip", "not-a-backup.zip"} {
		resp, rerr := sys.DeleteBackup(ctx, &pb.DeleteBackupRequest{Name: bad})
		if rerr != nil {
			t.Fatal(rerr)
		}
		if resp.GetStatus().GetCode() == "" {
			t.Fatalf("非法名 %q 应被拒绝", bad)
		}
	}

	if resp, rerr := sys.DeleteBackup(ctx, &pb.DeleteBackupRequest{Name: name}); rerr != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("正常删除应成功，实际 err=%v status=%+v", rerr, resp.GetStatus())
	}
	if _, err := os.Lstat(filepath.Join(dir, name)); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("删除后文件应真没了")
	}
	if resp, rerr := sys.DeleteBackup(ctx, &pb.DeleteBackupRequest{Name: name}); rerr != nil || resp.GetStatus().GetCode() == "" {
		t.Fatal("重复删除应回 NotFound 类错误，而不是假装成功")
	}

	// 恢复一个不存在的备份：拒绝；路径穿越：拒绝。
	if resp, rerr := sys.RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: name}); rerr != nil || resp.GetStatus().GetCode() == "" {
		t.Fatal("恢复不存在的备份应被拒绝")
	}
	if resp, rerr := sys.RestoreData(ctx, &pb.RestoreDataRequest{BackupPath: "../evil.zip"}); rerr != nil || resp.GetStatus().GetCode() == "" {
		t.Fatal("路径穿越的恢复请求应被拒绝")
	}
}

// ---------------------------------------------------------------- 测试工具

// backupOnce 走一遍完整备份流，回产物文件名。
func backupOnce(t *testing.T, sys pb.SystemServiceClient) string {
	t.Helper()
	stream, err := sys.BackupData(context.Background(), &pb.BackupDataRequest{})
	if err != nil {
		t.Fatal(err)
	}
	for {
		frame, rerr := stream.Recv()
		if rerr != nil {
			t.Fatalf("备份流断开：%v", rerr)
		}
		if frame.GetDone() {
			if code := frame.GetStatus().GetCode(); code != "" {
				t.Fatalf("备份失败：%s（%s）", code, frame.GetStatus().GetMessage())
			}
			return filepath.Base(frame.GetPath())
		}
	}
}

// tamperAuditDbInZip 把 zip 里的 audit.db **真改一条记录**（SQL 改 detail，
// record_hash 必然对不上），并把 manifest 的哈希**同步重算** —— 绕过第一道
// （哈希比对），专测第二道（链校验）咬不咬。盲改字节不可靠：改到空闲区
// 两道都咬不住，校验照样绿（实测踩过），所以必须是"改内容"这个真形态。
func tamperAuditDbInZip(t *testing.T, path string) {
	t.Helper()
	zr, err := zip.OpenReader(path)
	if err != nil {
		t.Fatal(err)
	}
	members := map[string][]byte{}
	for _, zf := range zr.File {
		rc, rerr := zf.Open()
		if rerr != nil {
			t.Fatal(rerr)
		}
		data, _ := io.ReadAll(rc)
		_ = rc.Close()
		members[zf.Name] = data
	}
	_ = zr.Close()

	// 抽出 audit.db，直接改一条记录的内容（哈希字段不动 → 重算必不一致）。
	dir := t.TempDir()
	auditPath := filepath.Join(dir, "audit.db")
	if err := os.WriteFile(auditPath, members["audit.db"], 0o600); err != nil {
		t.Fatal(err)
	}
	st, err := storage.Open(auditPath, storage.Options{})
	if err != nil {
		t.Fatal(err)
	}
	res, err := st.Writer().ExecContext(context.Background(),
		`UPDATE audit_log SET detail = detail || '（被改过）' WHERE seq = (SELECT MIN(seq) FROM audit_log)`)
	if err != nil {
		_ = st.Close()
		t.Fatal(err)
	}
	affected, _ := res.RowsAffected()
	_ = st.Close()
	if affected == 0 {
		t.Fatal("前置：包里的审计链应有至少一条记录（备份前先造一条审计）")
	}
	tampered, err := os.ReadFile(auditPath)
	if err != nil {
		t.Fatal(err)
	}
	members["audit.db"] = tampered

	var manifest backupManifest
	if err := json.Unmarshal(members["manifest.json"], &manifest); err != nil {
		t.Fatal(err)
	}
	for i := range manifest.Files {
		if manifest.Files[i].Name == "audit.db" {
			sum := sha256Of(tampered)
			manifest.Files[i].SHA256 = sum
			manifest.Files[i].Bytes = int64(len(tampered))
		}
	}
	fresh, _ := json.MarshalIndent(manifest, "", "  ")
	members["manifest.json"] = fresh

	out, err := os.CreateTemp(filepath.Dir(path), "tamper-*.zip")
	if err != nil {
		t.Fatal(err)
	}
	part := out.Name()
	zw := zip.NewWriter(out)
	order := []string{"manifest.json", "sagept.db", "audit.db", "audit.key"}
	for _, m := range order {
		data, ok := members[m]
		if !ok {
			continue
		}
		hdr := &zip.FileHeader{Name: m, Method: zip.Deflate}
		w, werr := zw.CreateHeader(hdr)
		if werr != nil {
			t.Fatal(werr)
		}
		if _, werr := w.Write(data); werr != nil {
			t.Fatal(werr)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := out.Close(); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(part, path); err != nil {
		t.Fatal(err)
	}
}

func sha256Of(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// writeTempFrom 把包内成员落成临时文件（校验用），测试结束自动清理。
func writeTempFrom(t *testing.T, data []byte) string {
	t.Helper()
	f, err := os.CreateTemp(t.TempDir(), "member-*.db")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.Write(data); err != nil {
		t.Fatal(err)
	}
	if err := f.Close(); err != nil {
		t.Fatal(err)
	}
	return f.Name()
}

var _ = time.Now
