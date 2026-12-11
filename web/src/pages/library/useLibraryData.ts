import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Paper, type TagsReply } from "../../api";

const PAGE_SIZE = 200; // 后端单页上限；超出部分用「加载更多」追加

/**
 * 文献库列表的数据层：筛选条件 + 列表请求 + 竞态防护 + 库内筛选防抖，
 * 以及「id → 标题」缓存（批量操作提示要用，列表翻页也不丢）。
 *
 * 竞态防护：requestVersion 只接受最后一次发起的请求结果——
 * 快速切换筛选时，先发后至的旧响应不会覆盖新响应。
 */
export function useLibraryData(summary: unknown) {
  const [papers, setPapers] = useState<Paper[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [tagInfo, setTagInfo] = useState<TagsReply | null>(null);

  // 筛选条件
  const [status, setStatus] = useState("");
  const [tag, setTag] = useState("");
  const [untaggedOnly, setUntaggedOnly] = useState(false);
  const [manualOnly, setManualOnly] = useState(false);
  const [q, setQ] = useState("");
  const [qInput, setQInput] = useState("");

  const knownTitles = useRef(new Map<string, string>());
  const requestVersion = useRef(0);

  const loadTags = useCallback(
    () =>
      api
        .tags()
        .then(setTagInfo)
        .catch(() => {}),
    [],
  );

  const load = useCallback(async () => {
    const version = ++requestVersion.current;
    setLoading(true);
    setErr("");
    try {
      const data = await api.papers({
        status: status || undefined,
        tag: untaggedOnly ? undefined : tag || undefined,
        untagged: untaggedOnly || undefined,
        needs_manual: manualOnly || undefined,
        q: q || undefined,
        limit: PAGE_SIZE,
      });
      if (version !== requestVersion.current) return;
      data.papers.forEach((p) => knownTitles.current.set(p.source_id, p.title));
      setPapers(data.papers);
      setTotal(data.total);
    } catch (e) {
      if (version === requestVersion.current) setErr(String(e));
    } finally {
      if (version === requestVersion.current) setLoading(false);
    }
  }, [status, tag, untaggedOnly, manualOnly, q]);

  useEffect(() => {
    void load();
    void loadTags();
  }, [load, loadTags, summary]);

  // 库内筛选防抖：每个按键一次请求在 200 条 × SQLite 上是浪费
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => setQ(qInput.trim()), 300);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [qInput]);

  const loadMore = useCallback(async () => {
    const version = requestVersion.current;
    setErr("");
    try {
      const data = await api.papers({
        status: status || undefined,
        tag: untaggedOnly ? undefined : tag || undefined,
        untagged: untaggedOnly || undefined,
        needs_manual: manualOnly || undefined,
        q: q || undefined,
        limit: PAGE_SIZE,
        offset: papers.length,
      });
      if (version !== requestVersion.current) return;
      data.papers.forEach((p) => knownTitles.current.set(p.source_id, p.title));
      setPapers((cur) => [...cur, ...data.papers]);
    } catch (e) {
      setErr(String(e));
    }
  }, [status, tag, untaggedOnly, manualOnly, q, papers.length]);

  return {
    papers, total, loading, err, tagInfo,
    status, setStatus, tag, setTag, untaggedOnly, setUntaggedOnly,
    manualOnly, setManualOnly,
    q, qInput, setQInput,
    load, loadMore, loadTags, knownTitles,
  };
}

export type LibraryData = ReturnType<typeof useLibraryData>;
