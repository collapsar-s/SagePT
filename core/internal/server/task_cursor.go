package server

import (
	"encoding/base64"
	"encoding/json"
	"strconv"
)

type taskCursor struct {
	CreatedAt string `json:"c"`
	ID        string `json:"i"`
}

func encodeTaskCursor(createdAt, id string) string {
	raw, _ := json.Marshal(taskCursor{CreatedAt: createdAt, ID: id})
	return base64.RawURLEncoding.EncodeToString(raw)
}

// decodeTaskCursor 返回（keyset 游标, 旧客户端数字偏移）。
// 旧版界面过去把数字偏移当 cursor 原样传回；保留该兼容路径，但新界面
// 始终使用 (created_at, id) 游标，插入新任务后页面不会漂移。
func decodeTaskCursor(cursor string) (taskCursor, int, bool) {
	if cursor == "" {
		return taskCursor{}, 0, true
	}
	if raw, err := base64.RawURLEncoding.DecodeString(cursor); err == nil {
		var c taskCursor
		if json.Unmarshal(raw, &c) == nil && c.CreatedAt != "" && c.ID != "" {
			return c, 0, true
		}
	}
	if n, err := strconv.Atoi(cursor); err == nil && n >= 0 {
		return taskCursor{}, n, false
	}
	return taskCursor{}, 0, true
}
