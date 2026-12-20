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

// SubscribeEvents 是当前项目的事件订阅：核心按项目作用域分区发布与过滤。
// 不再存在不携带项目即可订阅全部项目业务事件的形态。
func (s *eventServer) SubscribeEvents(req *pb.SubscribeEventsRequest, stream pb.EventService_SubscribeEventsServer) error {
	projectID, serr := projectIDFromContext(stream.Context())
	if serr != nil {
		return scopeGrpcError(serr)
	}
	ch, cancel := s.deps.Bus.Subscribe(stream.Context(), req.GetTypes(), projectID)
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
func (s *eventServer) GetRecentEvents(ctx context.Context, req *pb.GetRecentEventsRequest) (*pb.GetRecentEventsResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.GetRecentEventsResponse{Status: ToPB(serr)}, nil
	}
	recent := s.deps.Bus.RecentForProject(req.GetSinceUtc(), int(req.GetLimit()), projectID)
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
