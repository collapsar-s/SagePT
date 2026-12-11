package server

import (
	"strconv"
)

func toInt32(in []int) []int32 {
	if len(in) == 0 {
		return nil
	}
	out := make([]int32, len(in))
	for i, v := range in {
		out[i] = int32(v)
	}
	return out
}

func toInts(in []int32) []int {
	if len(in) == 0 {
		return nil
	}
	out := make([]int, len(in))
	for i, v := range in {
		out[i] = int(v)
	}
	return out
}

func itoa(n int) string { return strconv.Itoa(n) }

// cursorOffset 把不透明游标解析成偏移量。空串或非法值一律当第一页 ——
// 游标是界面从上一页原样带回的，非法游标说明是调用方构造错了，
// 此时"回到第一页"比"报错中断"更不容易把用户卡死。
func cursorOffset(cursor string) int {
	if cursor == "" {
		return 0
	}
	n, err := strconv.Atoi(cursor)
	if err != nil || n < 0 {
		return 0
	}
	return n
}
