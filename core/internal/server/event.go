package server

import (
	"context"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/event"
)

type eventServer struct {
	pb.UnimplementedEventServiceServer
	deps Deps
}

// SubscribeEvents 是全局事件订阅：一次订阅后所有状态变化由此推送。
//
// 为什么必须有全局入口（§8.1 的接口归属缺口说明）：
// 只有 WatchTasks / WatchWorkflowRun 时，审批、审计降级、代理异常、AI 降级
// 这几类变化没有任何推送通道 —— 而它们恰恰是最需要立刻看到的那几类。
func (s *eventServer) SubscribeEvents(req *pb.SubscribeEventsRequest, stream pb.EventService_SubscribeEventsServer) error {
	ch, cancel := s.deps.Bus.Subscribe(stream.Context(), req.GetTypes(), req.GetProjectId())
	defer cancel()

	for {
		select {
		case e, ok := <-ch:
			if !ok {
				return nil
			}
			if err := stream.Send(toPBEvent(e)); err != nil {
				return err
			}
		case <-stream.Context().Done():
			return nil
		}
	}
}

// GetRecentEvents 用于断线补拉。事件本身不持久化 —— 它是"通知"，
// 真相在各业务表里；所以补拉只能覆盖进程内保留的那一段。
func (s *eventServer) GetRecentEvents(_ context.Context, req *pb.GetRecentEventsRequest) (*pb.GetRecentEventsResponse, error) {
	recent := s.deps.Bus.Recent(req.GetSinceUtc(), int(req.GetLimit()))
	out := &pb.GetRecentEventsResponse{Status: OK()}
	for _, e := range recent {
		out.Events = append(out.Events, toPBEvent(e))
	}
	return out, nil
}

func toPBEvent(e event.Event) *pb.Event {
	return &pb.Event{
		EventId:      e.EventID,
		Type:         e.Type,
		Source:       e.Source,
		Actor:        e.Actor,
		ProjectId:    e.ProjectID,
		TaskId:       e.TaskID,
		TimestampUtc: e.TimestampUTC,
		Payload:      e.Payload,
		Critical:     e.Critical,
	}
}
