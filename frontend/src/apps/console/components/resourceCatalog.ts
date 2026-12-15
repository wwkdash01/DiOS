import { t } from "../../../lib/i18n";

export function isHttpEndpoint(value?: string) {
  try {
    const url = new URL(value || "");
    return url.protocol === "https:" || url.protocol === "http:";
  } catch {
    return false;
  }
}

export function confirmRemoval(name: string, skill = false) {
  const message = t("删除「{0}」的登记？请先解除智能体绑定。删除登记不会停止运行中的实例。", [name]);
  return window.confirm(skill ? message + "\n" + t("同时删除工作区中该 Skill 的本地目录。") : message);
}
