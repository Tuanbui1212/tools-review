import { Tag } from "antd";

import { MATERIAL_STAGE_CONFIG, type MaterialStage } from "../types";

/** Tư liệu con đang ở bước nào. Bước mới chưa có nhãn vẫn hiện được mã của bước. */
export function MaterialStageTag({ stage }: { stage: MaterialStage }) {
  const conf = MATERIAL_STAGE_CONFIG[stage] ?? { label: stage, color: "default" };
  return (
    <Tag color={conf.color} style={{ margin: 0 }}>
      {conf.label}
    </Tag>
  );
}
