import {
  TrashIcon,
  BookOpenIcon,
  EditIcon,
  FilmIcon,
  PageHeader,
  UsersIcon,
  useAuth,
  errorMessage,
  LoadError,
  shouldShowLoadError,
} from "@crt/shared";
import { Alert, App, Button, Popconfirm, Spin, Tabs, Tag } from "antd";
import { useMemo } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ChapterListTab } from "../../chapters";
import { ProjectMembersTab } from "../components/ProjectMembersTab";
import { ProjectSettingsTab } from "../components/ProjectSettingsTab";
import { useDeleteProject, useProject, useRestoreProject } from "../hooks/useProjects";
import {
  AUTOMATION_LEVEL_LABELS,
  COMIC_TYPE_LABELS,
} from "../types";

export function ProjectDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const { user: actor } = useAuth();

  const projectId = Number(id);
  const projectQuery = useProject(projectId);
  const project = projectQuery.data;
  const restoreProject = useRestoreProject();
  const deleteProject = useDeleteProject();
  const { message } = App.useApp();
  const isArchived = Boolean(project?.deleted_at);

  const canRestore = useMemo(() => {
    if (!actor || !project) return false;
    return actor.system_role === "admin" || actor.system_role === "root" || project.my_role === "owner";
  }, [actor, project]);

  // Dự án đã xoá chỉ được xem; muốn sửa phải khôi phục trước (D061)
  const canManage = useMemo(() => {
    if (!actor || !project || isArchived) return false;
    return actor.system_role === "admin" || project.my_role === "owner";
  }, [actor, project, isArchived]);

  const canEdit = useMemo(() => {
    if (!actor || !project || isArchived) return false;
    return (
      actor.system_role === "admin" ||
      actor.system_role === "root" ||
      project.my_role === "owner" ||
      project.my_role === "member"
    );
  }, [actor, project, isArchived]);

  const handleDelete = async () => {
    try {
      await deleteProject.mutateAsync(projectId);
      message.success("Đã xoá dự án");
      navigate("/projects");
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  const handleRestore = async () => {
    try {
      await restoreProject.mutateAsync(projectId);
      message.success("Đã khôi phục dự án");
      projectQuery.refetch();
    } catch (err) {
      message.error(errorMessage(err));
    }
  };

  if (projectQuery.isLoading) {
    return (
      <div style={{ textAlign: "center", padding: "80px 0" }}>
        <Spin size="large" tip="Đang tải dữ liệu dự án..." />
      </div>
    );
  }

  if (shouldShowLoadError(projectQuery.error, Boolean(project)) || !project) {
    return (
      <LoadError
        error={projectQuery.error}
        notFoundTitle="Không mở được dự án"
        backLabel="Quay lại danh sách dự án"
        onBack={() => navigate("/projects")}
        onRetry={() => void projectQuery.refetch()}
      />
    );
  }

  const items = [
    {
      key: "chapters",
      label: (
        <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <FilmIcon size={16} />
          <span>Danh sách Tập truyện</span>
        </span>
      ),
      children: isArchived ? (
        <Alert type="info" showIcon message="Khôi phục dự án để xem và làm việc với các tập truyện." />
      ) : (
        <ChapterListTab
          projectId={projectId}
          canEdit={canEdit}
          canManage={canManage}
        />
      ),
    },
    {
      key: "members",
      label: (
        <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <UsersIcon size={16} />
          <span>Thành viên ({project.members_count})</span>
        </span>
      ),
      children: <ProjectMembersTab project={project} canManage={canManage} />,
    },
    {
      key: "settings",
      label: (
        <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <BookOpenIcon size={16} />
          <span>Cấu hình & Thiết lập</span>
        </span>
      ),
      children: <ProjectSettingsTab project={project} canManage={canManage} />,
    },
  ];

  return (
    <>
      <Link to="/projects" style={{ display: "inline-block", marginBottom: 16 }}>
        ← Quay lại danh sách dự án
      </Link>

      <PageHeader
        title={
          <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <span>{project.name}</span>
            {project.my_role === "owner" && <Tag color="gold">Chủ sở hữu</Tag>}
            {project.my_role === "member" && <Tag color="blue">Thành viên</Tag>}
            {project.deleted_at && <Tag color="error">Đã xoá</Tag>}
          </div>
        }
        subtitle={
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", marginTop: 4 }}>
            <span>Loại: <strong>{COMIC_TYPE_LABELS[project.comic_type]}</strong></span>
            <span>•</span>
            <span>Tự động: <strong>{AUTOMATION_LEVEL_LABELS[project.automation_level]?.title}</strong></span>
            <span>•</span>
            <span>Tạo bởi: <strong>@{project.owner_username}</strong></span>
          </div>
        }
      />

      {isArchived && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message="Dự án đã bị xoá"
          description="Dự án chỉ xem được. Khôi phục để tiếp tục chỉnh sửa, mời thành viên và làm việc với các tập truyện."
          action={
            canRestore ? (
              <Button type="primary" loading={restoreProject.isPending} onClick={handleRestore}>
                Khôi phục dự án
              </Button>
            ) : undefined
          }
        />
      )}

      <Tabs defaultActiveKey="chapters" items={items} />

      {canManage && (
        <div style={{ display: "flex", justifyContent: "flex-end", flexWrap: "wrap", gap: 12, marginTop: 24 }}>
          <Button
            icon={<EditIcon size={16} />}
            onClick={() => navigate(`/projects/${project.id}/edit`)}
          >
            Chỉnh sửa dự án
          </Button>
          <Popconfirm
            title="Xoá dự án này?"
            description="Dự án sẽ ẩn khỏi danh sách và có thể khôi phục."
            okText="Xoá"
            cancelText="Huỷ"
            okButtonProps={{ danger: true }}
            onConfirm={handleDelete}
          >
            <Button danger icon={<TrashIcon size={16} />} loading={deleteProject.isPending}>
              Xoá dự án
            </Button>
          </Popconfirm>
        </div>
      )}
    </>
  );
}
