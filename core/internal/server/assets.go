// 资产中心第一批的读取接口。写入不在这里：资产唯一的产生来源是
// 执行器收尾（与扫描结果同一事务、同一审计链节），界面对资产没有写入口。
package server

import (
	"context"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

type assetServer struct {
	pb.UnimplementedAssetServiceServer
	deps Deps
}

func toPBAsset(a storage.AssetRow) *pb.Asset {
	return &pb.Asset{
		Id:           a.ID,
		ProjectId:    a.ProjectID,
		Host:         a.Host,
		Port:         int32(a.Port),
		Type:         a.Type,
		Name:         a.Name,
		Value:        a.Value,
		State:        a.State,
		Risk:         a.Risk,
		Tags:         a.Tags,
		SourceTaskId: a.SourceTaskID,
		FirstSeenAt:  a.FirstSeenAt,
		LastSeenAt:   a.LastSeenAt,
	}
}

func (s *assetServer) ListAssets(ctx context.Context, req *pb.ListAssetsRequest) (*pb.ListAssetsResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListAssetsResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, lerr := s.deps.Store.ListAssets(ctx, storage.AssetFilter{
		ProjectID: projectID,
		State:     req.GetState(),
		Keyword:   req.GetKeyword(),
		Limit:     limit,
		Offset:    cursorOffset(page.GetCursor()),
	})
	if lerr != nil {
		return &pb.ListAssetsResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.ListAssetsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, a := range rows {
		out.Assets = append(out.Assets, toPBAsset(a))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// ListAssetRelations 资产关系链（2026-10-08 关系链批起为真数据）。
//
// 只读接口：关系的唯一产生路径是执行器收尾的沉淀事务（与资产同一事务），
// **不设手动补录**。分页是"服务端截断 + 如实报总数"（不做游标）——
// 关系图的 V1 是"列出来看"，不是逐页翻。
func (s *assetServer) ListAssetRelations(ctx context.Context, req *pb.ListAssetRelationsRequest) (*pb.ListAssetRelationsResponse, error) {
	_ = req
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListAssetRelationsResponse{Status: ToPB(pserr)}, nil
	}
	rows, total, lerr := s.deps.Store.ListAssetRelations(ctx, projectID)
	if lerr != nil {
		return &pb.ListAssetRelationsResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.ListAssetRelationsResponse{Total: total, Status: OK()}
	for _, r := range rows {
		out.Relations = append(out.Relations, &pb.AssetRelation{
			Id:            r.ID,
			ProjectId:     r.ProjectID,
			FromAssetId:   r.FromAssetID,
			FromAssetName: r.FromName,
			FromAssetType: r.FromType,
			ToAssetId:     r.ToAssetID,
			ToAssetName:   r.ToName,
			ToAssetType:   r.ToType,
			RelationType:  r.RelationType,
			SourceTaskId:  r.SourceTaskID,
			FirstSeenAt:   r.FirstSeenAt,
			LastSeenAt:    r.LastSeenAt,
		})
	}
	return out, nil
}

// ListAssetChanges 变化流水（变化记录批次起为真数据）。
// 只读接口：变化的唯一产生路径是执行器收尾的沉淀事务，不设手动补录。
func (s *assetServer) ListAssetChanges(ctx context.Context, req *pb.ListAssetChangesRequest) (*pb.ListAssetChangesResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListAssetChangesResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, lerr := s.deps.Store.ListAssetChanges(ctx, storage.AssetChangeFilter{
		ProjectID:  projectID,
		ChangeType: req.GetChangeType(),
		Limit:      limit,
		Offset:     cursorOffset(page.GetCursor()),
	})
	if lerr != nil {
		return &pb.ListAssetChangesResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.ListAssetChangesResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, c := range rows {
		out.Changes = append(out.Changes, &pb.AssetChange{
			Id:           c.ID,
			AssetId:      c.AssetID,
			AssetName:    c.AssetName,
			ProjectId:    c.ProjectID,
			ChangeType:   c.ChangeType,
			BeforeValue:  c.BeforeValue,
			AfterValue:   c.AfterValue,
			SourceTaskId: c.SourceTaskID,
			ChangedAt:    c.ChangedAt,
		})
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}
