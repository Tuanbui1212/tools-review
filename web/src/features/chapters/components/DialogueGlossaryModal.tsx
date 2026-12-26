import { errorMessage } from "@crt/shared";
import {
  BookOutlined,
  DeleteOutlined,
  PlusOutlined,
} from "@ant-design/icons";
import {
  Alert,
  Button,
  Form,
  Input,
  message,
  Modal,
  Popconfirm,
  Select,
  Table,
  Tag,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import React from "react";

import {
  useCreateGlossary,
  useDeleteGlossary,
  useProjectGlossaries,
} from "../hooks/useDialogues";
import type { ProjectGlossary } from "../types";

const { Text } = Typography;

interface Props {
  open: boolean;
  onClose: () => void;
  projectId: number;
  canEdit: boolean;
}

const CATEGORY_MAP: Record<string, { label: string; color: string }> = {
  character: { label: "Nhân vật", color: "blue" },
  skill: { label: "Chiêu thức", color: "purple" },
  location: { label: "Địa danh", color: "green" },
  general: { label: "Chung", color: "default" },
};

export const DialogueGlossaryModal: React.FC<Props> = ({
  open,
  onClose,
  projectId,
  canEdit,
}) => {
  const [form] = Form.useForm();
  const { data: glossaries = [], isLoading, isError, error, refetch } = useProjectGlossaries(projectId);
  const createMutation = useCreateGlossary(projectId);
  const deleteMutation = useDeleteGlossary(projectId);

  const handleCreate = async (values: {
    term_source: string;
    term_target: string;
    category: string;
  }) => {
    try {
      await createMutation.mutateAsync(values);
      message.success("Đã thêm từ mới vào từ điển!");
      form.resetFields();
    } catch (err) {
      message.error(`Lỗi khi thêm từ vào từ điển: ${errorMessage(err)}`);
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await deleteMutation.mutateAsync(id);
      message.success("Đã xóa mục từ điển");
    } catch (err) {
      message.error(`Lỗi khi xóa từ điển: ${errorMessage(err)}`);
    }
  };

  const columns: ColumnsType<ProjectGlossary> = [
    {
      title: "Từ gốc OCR nhầm",
      dataIndex: "term_source",
      key: "term_source",
      render: (val: string) => <Text strong style={{ color: "var(--crt-red)" }}>{val}</Text>,
    },
    {
      title: "Từ chuẩn hóa thay thế",
      dataIndex: "term_target",
      key: "term_target",
      render: (val: string) => <Text strong style={{ color: "var(--crt-green)" }}>{val}</Text>,
    },
    {
      title: "Phân loại",
      dataIndex: "category",
      key: "category",
      render: (cat: string) => {
        const conf = CATEGORY_MAP[cat] || CATEGORY_MAP.general;
        return <Tag color={conf.color}>{conf.label}</Tag>;
      },
    },
    ...(canEdit
      ? [
          {
            title: "Hành động",
            key: "action",
            width: 80,
            render: (_: unknown, record: ProjectGlossary) => (
              <Popconfirm
                title="Xóa từ này?"
                onConfirm={() => handleDelete(record.id)}
                okText="Xóa"
                cancelText="Hủy"
              >
                <Button
                  type="text"
                  danger
                  size="small"
                  icon={<DeleteOutlined />}
                />
              </Popconfirm>
            ),
          },
        ]
      : []),
  ];

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      title={
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <BookOutlined style={{ color: "var(--crt-blue)" }} />
          <span>Từ điển Thuật ngữ Dự án (Project Glossary)</span>
        </div>
      }
      width={680}
    >
      <div style={{ marginBottom: 16 }}>
        <Text type="secondary" style={{ fontSize: 13 }}>
          Tự động thay thế các từ ngữ, tên riêng nhân vật hoặc chiêu thức mà OCR thường nhận diện sai
          sang tên chuẩn hóa khi chạy nhận diện AI.
        </Text>
      </div>

      {canEdit && (
        <Form
          form={form}
          layout="inline"
          onFinish={handleCreate}
          initialValues={{ category: "character" }}
          style={{ marginBottom: 20 }}
        >
          <Form.Item
            name="term_source"
            rules={[{ required: true, message: "Nhập từ gốc nhận diện nhầm" }]}
            style={{ flex: 1, minWidth: 140 }}
          >
            <Input placeholder="Từ gốc (vd: Ka-ka-ro-to)" />
          </Form.Item>
          <Form.Item
            name="term_target"
            rules={[{ required: true, message: "Nhập từ chuẩn hóa" }]}
            style={{ flex: 1, minWidth: 140 }}
          >
            <Input placeholder="Từ chuẩn (vd: Kakarot)" />
          </Form.Item>
          <Form.Item name="category" style={{ width: 120 }}>
            <Select
              options={[
                { value: "character", label: "Nhân vật" },
                { value: "skill", label: "Chiêu thức" },
                { value: "location", label: "Địa danh" },
                { value: "general", label: "Chung" },
              ]}
            />
          </Form.Item>
          <Form.Item>
            <Button
              type="primary"
              htmlType="submit"
              icon={<PlusOutlined />}
              loading={createMutation.isPending}
            >
              Thêm
            </Button>
          </Form.Item>
        </Form>
      )}

      {isError && (
        <Alert
          type="error"
          showIcon
          message={errorMessage(error)}
          action={<Button onClick={() => void refetch()}>Thử lại</Button>}
          style={{ marginBottom: 16 }}
        />
      )}
      <Table
        dataSource={glossaries}
        columns={columns}
        rowKey="id"
        loading={isLoading}
        pagination={{ pageSize: 6 }}
        size="small"
      />
    </Modal>
  );
};
