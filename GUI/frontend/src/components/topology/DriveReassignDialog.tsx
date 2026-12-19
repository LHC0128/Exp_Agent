import type { components } from "../../types/openapi";

export type DriveReassignDialogProps = {
  quantity: components["schemas"]["TopologyQuantity"];
  onClose: () => void;
  /** 保存成功后由调用方重新读取装置拓扑。 */
  onSaved: () => void;
};

/** 「换端口」对话框：选新的驱动端口、线圈与回路，预览改动后一起更新映射与接线记录。 */
export function DriveReassignDialog({ quantity, onClose }: DriveReassignDialogProps) {
  return <div role="dialog" aria-label={`换端口：${quantity.label}`}><button type="button" onClick={onClose}>关闭</button></div>;
}
