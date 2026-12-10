import { useState } from "react";
import { api, type TagsReply } from "../../api";
import { ConfirmModal, TextPromptModal } from "../../components/Modal";

/**
 * 分组筛选条 + 分组管理（新建/重命名/删除）。
 * 分组 CRUD 的 API 调用收敛在这里；筛选联动（当前选中分组被改名/删除后
 * 怎么调整过滤条件、刷新列表）通过 onGroupMutated 交回页面处理。
 */
export default function GroupChips({
  tagInfo,
  tag,
  untaggedOnly,
  onSelectAll,
  onSelectGroup,
  onSelectUntagged,
  onGroupMutated,
  onError,
}: {
  tagInfo: TagsReply | null;
  tag: string;
  untaggedOnly: boolean;
  onSelectAll: () => void;
  onSelectGroup: (name: string) => void;
  onSelectUntagged: () => void;
  /** 分组变化后由页面统一刷新（含当前过滤条件的联动调整）。 */
  onGroupMutated: (change: { kind: "create" | "rename" | "delete"; name: string; oldName?: string }) => void;
  onError: (msg: string) => void;
}) {
  const [creating, setCreating] = useState(false);
  const [renaming, setRenaming] = useState<{ name: string } | null>(null);
  const [deleting, setDeleting] = useState<{ name: string; count: number } | null>(null);
  const [busy, setBusy] = useState(false);

  const groups = tagInfo?.tags ?? [];

  const doRename = async (oldName: string, newName: string) => {
    setBusy(true);
    try {
      await api.renameTag(oldName, newName);
      setRenaming(null);
      onGroupMutated({ kind: "rename", name: newName, oldName });
    } catch (e) {
      onError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const doDelete = async (name: string) => {
    setBusy(true);
    try {
      await api.deleteTag(name);
      setDeleting(null);
      onGroupMutated({ kind: "delete", name });
    } catch (e) {
      onError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const doCreate = async (name: string) => {
    setBusy(true);
    try {
      await api.createTag(name);
      setCreating(false);
      onGroupMutated({ kind: "create", name });
    } catch (e) {
      onError(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="lib-groups"
      onKeyDown={(e) => {
        if (
          (e.key === "Enter" || e.key === " ") &&
          (e.target as HTMLElement).tagName === "SPAN"
        ) {
          e.preventDefault();
          (e.target as HTMLElement).click();
        }
      }}
    >
      <span className="hint row-label">分组</span>
      <div className="chips">
        <span
          role="button"
          tabIndex={0}
          className={`chip ${tag === "" && !untaggedOnly ? "on" : ""}`}
          onClick={onSelectAll}
        >
          不限
        </span>
        {groups.slice(0, 12).map((g) => (
          <span
            key={g.name}
            role="button"
            tabIndex={0}
            className={`chip ${tag === g.name && !untaggedOnly ? "on" : ""}`}
            onClick={() => onSelectGroup(g.name)}
            title={g.name}
          >
            {g.name.length > 18 ? g.name.slice(0, 18) + "…" : g.name} {g.count}
            <span
              className="grp-act"
              title="重命名"
              onClick={(e) => {
                e.stopPropagation();
                setRenaming({ name: g.name });
              }}
            >
              ✎
            </span>
            <span
              className="grp-act"
              title="删除分组（论文回未分组）"
              onClick={(e) => {
                e.stopPropagation();
                setDeleting({ name: g.name, count: g.count });
              }}
            >
              ✕
            </span>
          </span>
        ))}
        {(tagInfo?.untagged ?? 0) > 0 && (
          <span
            className={`chip ${untaggedOnly ? "on" : ""}`}
            role="button"
            tabIndex={0}
            onClick={onSelectUntagged}
            title="检索全量入库等来源不明的论文"
          >
            未分组 {tagInfo!.untagged}
          </span>
        )}
        <span
          className="chip chip-new"
          role="button"
          tabIndex={0}
          style={{ cursor: "pointer" }}
          onClick={() => setCreating(true)}
        >
          ＋ 新建分组
        </span>
      </div>

      {creating && (
        <TextPromptModal
          title="新建分组"
          label="先建空分组、之后再归类也可以。"
          confirmText="创建"
          busy={busy}
          onCancel={() => setCreating(false)}
          onConfirm={doCreate}
        />
      )}
      {renaming && (
        <TextPromptModal
          title="重命名分组"
          label={`「${renaming.name}」的新名称（组内论文同步更新）`}
          initial={renaming.name}
          confirmText="重命名"
          busy={busy}
          onCancel={() => setRenaming(null)}
          onConfirm={(name) => void doRename(renaming.name, name)}
        />
      )}
      {deleting && (
        <ConfirmModal
          title={`删除分组「${deleting.name}」？`}
          confirmText="删除分组"
          danger
          busy={busy}
          busyText="删除中…"
          onCancel={() => setDeleting(null)}
          onConfirm={() => void doDelete(deleting.name)}
        >
          <p>组内 {deleting.count} 篇论文将回到未分组，论文本身不会被删除。</p>
        </ConfirmModal>
      )}
    </div>
  );
}
