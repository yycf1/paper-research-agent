import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as pdfjsLib from "pdfjs-dist";
import {
  ArrowLeft,
  BookOpen,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Download,
  ExternalLink,
  FileText,
  ListTree,
  Loader2,
  Maximize2,
  Minimize2,
  PanelLeft,
  Plus,
  Trash2,
  Upload,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { v4Api } from "../api";
import { getPaperOfficialLink } from "../paperLinks";
import ChatView from "../pages/ChatView";
import type {
  BBoxRect,
  FavoriteModel,
  HighlightColor,
  MarginCard,
  NoteActionItem,
  NotebookDoc,
  PaperDetail,
  PaperItem,
  PaperLayout,
  ReaderJumpTarget,
} from "../types";
import ConfirmDialog from "./ConfirmDialog";
import NotebookEditor from "./NotebookEditor";
import RichMarkdown from "./RichMarkdown";

// 本地打包 PDF.js Worker（零外网依赖，附加版本号避免旧 MIME 缓存）
pdfjsLib.GlobalWorkerOptions.workerSrc = `${new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url,
).toString()}?v=2`;

const COLOR_META: Record<HighlightColor, { label: string; bg: string; border: string; dot: string }> = {
  yellow: { label: "重点", bg: "var(--hl-yellow)", border: "var(--hl-yellow-border)", dot: "#eab308" },
  blue: { label: "方法", bg: "var(--hl-blue)", border: "var(--hl-blue-border)", dot: "#0ea5e9" },
  red: { label: "疑问", bg: "var(--hl-red)", border: "var(--hl-red-border)", dot: "#f43f5e" },
};

interface SelectionPopupState {
  x: number;
  y: number;
  page: number;
  quote: string;
  bbox: BBoxRect[];
}

interface LoadedPdfState {
  paperId: string;
  doc: pdfjsLib.PDFDocumentProxy | null;
  numPages: number;
  error: string;
}

interface PendingSideNbSave {
  targetId: string | null;
  title: string;
  content: string;
  projectId: string | null;
  paperId: string | null;
  seq: number;
}

function makeDefaultNotebookTitle(paperTitle: string | undefined, existing: NotebookDoc[]): string {
  const cleanPaper = (paperTitle || "").replace(/\s+/g, " ").trim();
  let prefix = cleanPaper;
  if (prefix.length > 32) {
    const cut = prefix.slice(0, 32);
    const lastSpace = cut.lastIndexOf(" ");
    prefix = (lastSpace >= 16 ? cut.slice(0, lastSpace) : cut).trim();
  }
  const stem = prefix ? `${prefix} 笔记` : "研究笔记";
  const used = new Set(existing.map((n) => n.title.trim()));
  if (!used.has(stem)) return stem;
  for (let i = 2; i < 100; i += 1) {
    const candidate = `${stem} ${i}`;
    if (!used.has(candidate)) return candidate;
  }
  return `${stem} ${Date.now().toString().slice(-4)}`;
}

export default function PdfReaderView({
  jumpTarget,
  peerPapers,
  notebooks,
  activeNotebookId,
  notebookExternalSyncRev = 0,
  onSelectNotebook,
  onNotebooksChanged,
  onNotebookDeleted,
  onNotebookMutated,
  onInsertToNotebook,
  onOpenFullscreenNotes,
  activeModel,
  models,
  onSwitchModel,
  onOpenSettings,
  onBack,
  onSelectPaper,
  onShowToast,
}: {
  jumpTarget: ReaderJumpTarget;
  peerPapers: PaperItem[];
  notebooks: NotebookDoc[];
  activeNotebookId: string | null;
  notebookExternalSyncRev?: number;
  onSelectNotebook: (id: string | null) => void;
  onNotebooksChanged: (nb: NotebookDoc, opts?: { select?: boolean }) => void;
  onNotebookDeleted: (deletedId: string) => void;
  onNotebookMutated?: (action: NoteActionItem, undone?: boolean) => void;
  onInsertToNotebook: (item: {
    paperId?: string;
    title: string;
    page?: number;
    color?: HighlightColor;
    quote: string;
    note?: string;
    sourceLabel?: string;
    bbox?: BBoxRect[];
  }) => Promise<NotebookDoc>;
  onOpenFullscreenNotes: (nbId?: string | null, meta?: { title: string; page: number }) => void;
  activeModel: string;
  models: FavoriteModel[];
  onSwitchModel: (modelId: string) => Promise<void> | void;
  onOpenSettings: () => void;
  onBack: () => void;
  onSelectPaper: (target: ReaderJumpTarget) => void;
  onShowToast: (msg: string) => void;
}) {
  const { paperId, projectId } = jumpTarget;
  const [paper, setPaper] = useState<PaperDetail | null>(null);
  const [layout, setLayout] = useState<PaperLayout | null>(null);
  const [cards, setCards] = useState<MarginCard[]>([]);
  const [metaFailedId, setMetaFailedId] = useState<string | null>(null);
  const loadingMeta = (!paper || paper.source_id !== paperId) && metaFailedId !== paperId;

  const [loadedPdf, setLoadedPdf] = useState<LoadedPdfState>({
    paperId: "",
    doc: null,
    numPages: 0,
    error: "",
  });
  const pdfDoc = loadedPdf.paperId === paperId ? loadedPdf.doc : null;
  const numPages = loadedPdf.paperId === paperId ? loadedPdf.numPages : 0;
  const pdfError = loadedPdf.paperId === paperId ? loadedPdf.error : "";

  const [currentPage, setCurrentPage] = useState(jumpTarget.page || 1);
  const [editingPage, setEditingPage] = useState(false);
  const [pageInput, setPageInput] = useState("");
  const [scale, setScale] = useState(1.1);
  const [leftOpen, setLeftOpen] = useState(false);
  const [rightTab, setRightTab] = useState<"hl" | "nb" | "qa">("hl");
  const [nbWide, setNbWide] = useState(false);
  const [qaStreamingPaperId, setQaStreamingPaperId] = useState<string | null>(null);
  const [qaUnreadPaperId, setQaUnreadPaperId] = useState<string | null>(null);
  const [colorFilter, setColorFilter] = useState<"all" | HighlightColor>("all");
  const rightTabRef = useRef(rightTab);
  useEffect(() => {
    rightTabRef.current = rightTab;
  }, [rightTab]);
  const qaStreaming = qaStreamingPaperId === paperId;
  const qaUnread = qaUnreadPaperId === paperId;

  const [selectionPopup, setSelectionPopup] = useState<SelectionPopupState | null>(null);
  const [activeCardId, setActiveCardId] = useState<string | null>(null);
  const [attachedQuote, setAttachedQuote] = useState<{
    paper_id: string;
    page: number;
    quote: string;
    bbox?: BBoxRect[];
  } | null>(null);
  const [focusHighlight, setFocusHighlight] = useState<{
    page: number;
    rects: BBoxRect[];
    nonce: number;
  } | null>(null);
  const [uploadingPdf, setUploadingPdf] = useState(false);
  const [retryingPdf, setRetryingPdf] = useState(false);

  // 右侧「边读边写」实时笔记本状态（按 docId + externalRev 派生，杜绝切笔记/新建笔记时串内容）
  const activeNotebook = notebooks.find((n) => n.id === activeNotebookId) || notebooks[0] || null;
  const currentNbId = activeNotebook?.id || null;
  const [nbDraft, setNbDraft] = useState<{
    docId: string | null;
    content: string;
    extRev: number;
  }>(() => ({
    docId: currentNbId,
    content: activeNotebook?.content || "",
    extRev: notebookExternalSyncRev,
  }));
  const [adoptedNewNbId, setAdoptedNewNbId] = useState<string | null>(null);
  const [nbNewEpoch, setNbNewEpoch] = useState(0);
  const [nbSaving, setNbSaving] = useState(false);

  // 下拉选择、新建浮层与删除确认弹窗状态
  const [nbMenuOpen, setNbMenuOpen] = useState(false);
  const [createNbOpen, setCreateNbOpen] = useState(false);
  const [newNbTitle, setNewNbTitle] = useState("");
  const [creatingNb, setCreatingNb] = useState(false);
  const [deleteNbTarget, setDeleteNbTarget] = useState<NotebookDoc | null>(null);
  const [deletingNb, setDeletingNb] = useState(false);
  const nbPickerRef = useRef<HTMLDivElement>(null);

  const nbSaveTimerRef = useRef<number | null>(null);
  const pendingNbSaveRef = useRef<PendingSideNbSave | null>(null);
  const nbSaveSeqRef = useRef(0);
  const lastAppliedSeqByIdRef = useRef<Map<string, number>>(new Map());
  const deletedNbIdsRef = useRef<Set<string>>(new Set());
  const inFlightCreateRef = useRef<Promise<NotebookDoc | null> | null>(null);
  const activeNbIdRef = useRef<string | null>(currentNbId);
  const notebookExternalSyncRevRef = useRef(notebookExternalSyncRev);

  useEffect(() => {
    activeNbIdRef.current = currentNbId;
  }, [currentNbId]);
  useEffect(() => {
    notebookExternalSyncRevRef.current = notebookExternalSyncRev;
  }, [notebookExternalSyncRev]);

  const draftMatchesCurrent =
    nbDraft.docId === currentNbId && nbDraft.extRev === notebookExternalSyncRev;
  const effectiveNbContent = draftMatchesCurrent ? nbDraft.content : activeNotebook?.content || "";
  const activeNotebookKey = currentNbId || "new";
  const editorMountKey =
    currentNbId === null || currentNbId === adoptedNewNbId ? `new-${nbNewEpoch}` : currentNbId;

  useEffect(() => {
    if (!nbMenuOpen && !createNbOpen) return;
    const onDown = (e: MouseEvent) => {
      if (nbPickerRef.current && !nbPickerRef.current.contains(e.target as Node)) {
        setNbMenuOpen(false);
        setCreateNbOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setNbMenuOpen(false);
        setCreateNbOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [nbMenuOpen, createNbOpen]);

  const viewerRef = useRef<HTMLDivElement>(null);
  const pageNodesRef = useRef<Map<number, HTMLDivElement>>(new Map());
  const programmaticScrollRef = useRef<{ targetPage: number; until: number } | null>(null);
  const progressTimerRef = useRef<number | null>(null);
  const focusSeqRef = useRef(0);

  const refreshPaperData = useCallback(() => {
    let active = true;

    v4Api
      .getPaper(paperId, { lite: true })
      .then((detail) => {
        if (!active) return;
        setPaper(detail);
        setMetaFailedId(null);
      })
      .catch(() => {
        if (active) setMetaFailedId(paperId);
      });

    v4Api
      .listAnnotations({ paper_id: paperId })
      .then((ann) => {
        if (active) setCards(ann.cards);
      })
      .catch(() => {});

    // 毫秒级书签目录接口，与 PDF 原文渲染完全解耦、绝不阻塞首屏
    v4Api
      .getPaperLayout(paperId, { fast: true })
      .then((lay) => {
        if (active) setLayout(lay);
      })
      .catch(() => {
        if (active) setLayout(null);
      });

    return () => {
      active = false;
    };
  }, [paperId]);

  useEffect(() => {
    return refreshPaperData();
  }, [refreshPaperData]);

  // 只要列表已知或详情确认有本地 PDF，第 0ms 直接并行加载 PDF.js，不等待任何元数据/目录接口
  const hasLocalPdf =
    paper && paper.source_id === paperId
      ? Boolean(paper.has_local_file && paper.local_file_type === "pdf")
      : Boolean(jumpTarget.hasLocalPdf);

  useEffect(() => {
    let cancelled = false;
    if (!hasLocalPdf) {
      return;
    }

    const task = pdfjsLib.getDocument({
      url: v4Api.paperFileUrl(paperId),
      withCredentials: true,
    });
    task.promise
      .then((doc) => {
        if (cancelled) {
          void task.destroy();
          return;
        }
        setLoadedPdf({ paperId, doc, numPages: doc.numPages, error: "" });
      })
      .catch((err) => {
        if (cancelled) return;
        setLoadedPdf({
          paperId,
          doc: null,
          numPages: 0,
          error: err instanceof Error ? err.message : "PDF 加载失败",
        });
      });

    return () => {
      cancelled = true;
      void task.destroy();
    };
  }, [hasLocalPdf, paperId]);

  const scrollToPage = useCallback((pageNum: number, yFraction?: number) => {
    const safePage = Math.max(1, pageNum);
    const container = viewerRef.current;
    const node = pageNodesRef.current.get(safePage);
    programmaticScrollRef.current = {
      targetPage: safePage,
      until: performance.now() + 800,
    };
    if (container && node) {
      const cRect = container.getBoundingClientRect();
      const nRect = node.getBoundingClientRect();
      const nodeTopInScroll = container.scrollTop + (nRect.top - cRect.top);
      const targetTop =
        nodeTopInScroll +
        (typeof yFraction === "number" ? Math.max(0, Math.min(0.9, yFraction)) * nRect.height - 100 : -16);
      container.scrollTo({ top: Math.max(0, targetTop), behavior: "smooth" });
    } else if (node) {
      node.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    setCurrentPage(safePage);
  }, []);

  // 监听滚轮/滚动条位置，实时同步顶部当前页码（不干扰按钮/目录平滑跳转）
  useEffect(() => {
    const container = viewerRef.current;
    if (!container || !pdfDoc || numPages <= 0) return;

    let rafId: number | null = null;

    const computeVisiblePage = (): number => {
      if (container.scrollTop <= 6) return 1;
      if (
        container.scrollHeight > container.clientHeight + 8 &&
        container.scrollTop + container.clientHeight >= container.scrollHeight - 6
      ) {
        return numPages;
      }
      const cRect = container.getBoundingClientRect();
      const anchorY = cRect.top + cRect.height * 0.38;
      let bestPage = 1;
      let bestOverlap = -1;
      let bestDist = Number.POSITIVE_INFINITY;

      for (const [pageNum, el] of pageNodesRef.current.entries()) {
        const r = el.getBoundingClientRect();
        if (r.height <= 0) continue;
        const overlap = Math.max(0, Math.min(r.bottom, cRect.bottom) - Math.max(r.top, cRect.top));
        const dist = Math.abs((r.top + r.bottom) / 2 - anchorY);
        if (
          overlap > bestOverlap + 24 ||
          (Math.abs(overlap - bestOverlap) <= 24 && dist < bestDist)
        ) {
          bestOverlap = overlap;
          bestDist = dist;
          bestPage = pageNum;
        }
      }
      return bestPage;
    };

    const syncPageFromScroll = () => {
      rafId = null;
      const detected = computeVisiblePage();
      const lock = programmaticScrollRef.current;
      if (lock) {
        if (detected === lock.targetPage || performance.now() >= lock.until) {
          programmaticScrollRef.current = null;
        } else {
          return;
        }
      }
      setCurrentPage((prev) => (prev === detected ? prev : detected));
    };

    const onScroll = () => {
      if (rafId !== null) return;
      rafId = window.requestAnimationFrame(syncPageFromScroll);
    };

    const cancelProgrammaticLock = () => {
      if (programmaticScrollRef.current) {
        programmaticScrollRef.current = null;
      }
    };

    container.addEventListener("scroll", onScroll, { passive: true });
    container.addEventListener("wheel", cancelProgrammaticLock, { passive: true });
    container.addEventListener("touchstart", cancelProgrammaticLock, { passive: true });
    container.addEventListener("pointerdown", cancelProgrammaticLock, { passive: true });

    return () => {
      container.removeEventListener("scroll", onScroll);
      container.removeEventListener("wheel", cancelProgrammaticLock);
      container.removeEventListener("touchstart", cancelProgrammaticLock);
      container.removeEventListener("pointerdown", cancelProgrammaticLock);
      if (rafId !== null) window.cancelAnimationFrame(rafId);
    };
  }, [pdfDoc, numPages, paperId, scale]);

  // 外部引用跳转（页码 + bbox 闪烁定位）
  useEffect(() => {
    if (!jumpTarget.page && !jumpTarget.quote) return;
    let cancelled = false;
    const targetPage = jumpTarget.page || 1;
    const initialY = jumpTarget.bbox && jumpTarget.bbox.length > 0 ? jumpTarget.bbox[0].y0 : undefined;

    const timer = window.setTimeout(() => {
      if (!cancelled) scrollToPage(targetPage, initialY);
    }, 240);

    if (jumpTarget.bbox && jumpTarget.bbox.length > 0) {
      const fid = window.setTimeout(() => {
        if (!cancelled) {
          setFocusHighlight({ page: targetPage, rects: jumpTarget.bbox!, nonce: jumpTarget.nonce || Date.now() });
        }
      }, 0);
      return () => {
        cancelled = true;
        window.clearTimeout(timer);
        window.clearTimeout(fid);
      };
    }

    if (jumpTarget.quote && paper?.has_local_file && paper.local_file_type === "pdf") {
      v4Api
        .locateQuote(paperId, jumpTarget.quote, jumpTarget.page)
        .then((loc) => {
          if (cancelled) return;
          if (loc.found && loc.rects.length > 0) {
            setFocusHighlight({ page: loc.page, rects: loc.rects, nonce: Date.now() });
            scrollToPage(loc.page, loc.rects[0]?.y0);
          }
        })
        .catch(() => {});
    }

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [jumpTarget, paper, paperId, scrollToPage]);

  // 记录阅读页码进度
  useEffect(() => {
    if (!paperId || numPages <= 0) return;
    if (progressTimerRef.current) window.clearTimeout(progressTimerRef.current);
    progressTimerRef.current = window.setTimeout(() => {
      v4Api.saveReadingProgress(paperId, currentPage, numPages, projectId).catch(() => {});
    }, 1000);
    return () => {
      if (progressTimerRef.current) window.clearTimeout(progressTimerRef.current);
    };
  }, [paperId, currentPage, numPages, projectId]);

  // 划选 PDF 文字弹出极简浮条
  const handleMouseUp = () => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed) {
      setSelectionPopup(null);
      return;
    }
    const text = sel.toString().trim();
    if (text.length < 2) {
      setSelectionPopup(null);
      return;
    }
    const range = sel.getRangeAt(0);
    let el: Node | null = range.commonAncestorContainer;
    while (el && !(el instanceof HTMLElement && el.dataset.pdfPage)) {
      el = el.parentNode;
    }
    const pageEl = el instanceof HTMLElement ? el : null;
    const pageNum = pageEl ? Number(pageEl.dataset.pdfPage) || currentPage : currentPage;
    const pageRect = pageEl ? pageEl.getBoundingClientRect() : null;

    const bboxes: BBoxRect[] = [];
    if (pageRect && pageRect.width > 0 && pageRect.height > 0) {
      const clientRects = Array.from(range.getClientRects());
      for (const r of clientRects) {
        if (r.width < 2 || r.height < 2) continue;
        bboxes.push({
          x0: Number(Math.max(0, (r.left - pageRect.left) / pageRect.width).toFixed(4)),
          y0: Number(Math.max(0, (r.top - pageRect.top) / pageRect.height).toFixed(4)),
          x1: Number(Math.min(1, (r.right - pageRect.left) / pageRect.width).toFixed(4)),
          y1: Number(Math.min(1, (r.bottom - pageRect.top) / pageRect.height).toFixed(4)),
        });
      }
    }

    const rect = range.getBoundingClientRect();
    setSelectionPopup({
      x: Math.min(window.innerWidth - 150, Math.max(130, rect.left + rect.width / 2)),
      y: Math.max(64, rect.top - 10),
      page: pageNum,
      quote: text.slice(0, 2000),
      bbox: bboxes.slice(0, 24),
    });
  };

  const handleQuickHighlight = async (color: HighlightColor) => {
    if (!selectionPopup) return;
    const snap = selectionPopup;
    setSelectionPopup(null);
    window.getSelection()?.removeAllRanges();
    const res = await v4Api.createAnnotation({
      paper_id: paperId,
      project_id: projectId || null,
      color,
      quote: snap.quote,
      note: "",
      page: snap.page,
      bbox: snap.bbox,
    });
    setCards((prev) => [res.card, ...prev]);
    setActiveCardId(res.card.id);
    setRightTab("hl");
  };

  const flushPendingNotebookSave = useCallback(async (): Promise<NotebookDoc | null> => {
    if (nbSaveTimerRef.current) {
      window.clearTimeout(nbSaveTimerRef.current);
      nbSaveTimerRef.current = null;
    }
    const pending = pendingNbSaveRef.current;
    if (!pending) {
      setNbSaving(false);
      return null;
    }
    pendingNbSaveRef.current = null;

    if (pending.targetId && deletedNbIdsRef.current.has(pending.targetId)) {
      setNbSaving(false);
      return null;
    }

    let effectiveId = pending.targetId;
    if (effectiveId === null && inFlightCreateRef.current) {
      const created = await inFlightCreateRef.current;
      if (created) effectiveId = created.id;
    }

    if (effectiveId && deletedNbIdsRef.current.has(effectiveId)) {
      setNbSaving(false);
      return null;
    }

    const runSave = async (): Promise<NotebookDoc | null> => {
      try {
        const res = await v4Api.saveNotebook({
          id: effectiveId,
          title: pending.title,
          content: pending.content,
          project_id: pending.projectId,
          paper_id: pending.paperId,
        });
        const saved = res.notebook;
        if (deletedNbIdsRef.current.has(saved.id)) {
          void v4Api.deleteNotebook(saved.id).catch(() => {});
          return null;
        }
        const prevSeq = lastAppliedSeqByIdRef.current.get(saved.id) ?? 0;
        if (pending.seq < prevSeq) return saved;
        lastAppliedSeqByIdRef.current.set(saved.id, pending.seq);

        const createdFromEmpty = effectiveId === null;
        if (createdFromEmpty) {
          if (pendingNbSaveRef.current && pendingNbSaveRef.current.targetId === null) {
            pendingNbSaveRef.current = { ...pendingNbSaveRef.current, targetId: saved.id };
          }
          if (activeNbIdRef.current === null) {
            setAdoptedNewNbId(saved.id);
            setNbDraft((prev) => (prev.docId === null ? { ...prev, docId: saved.id } : prev));
          }
        }
        onNotebooksChanged(saved, { select: createdFromEmpty && activeNbIdRef.current === null });
        return saved;
      } catch {
        return null;
      } finally {
        if (nbSaveSeqRef.current === pending.seq && !pendingNbSaveRef.current) {
          setNbSaving(false);
        }
      }
    };

    const promise = runSave();
    if (effectiveId === null) {
      inFlightCreateRef.current = promise;
      void promise.finally(() => {
        if (inFlightCreateRef.current === promise) inFlightCreateRef.current = null;
      });
    }
    return promise;
  }, [onNotebooksChanged]);

  const flushSaveRef = useRef(flushPendingNotebookSave);
  useEffect(() => {
    flushSaveRef.current = flushPendingNotebookSave;
  }, [flushPendingNotebookSave]);

  useEffect(() => {
    return () => {
      void flushSaveRef.current();
    };
  }, []);

  const handleSelectionInsertToNotebook = async () => {
    if (!selectionPopup) return;
    const snap = selectionPopup;
    setSelectionPopup(null);
    window.getSelection()?.removeAllRanges();

    const res = await v4Api.createAnnotation({
      paper_id: paperId,
      project_id: projectId || null,
      color: "yellow",
      quote: snap.quote,
      note: "",
      page: snap.page,
      bbox: snap.bbox,
    });
    setCards((prev) => [res.card, ...prev]);
    await flushPendingNotebookSave();
    await onInsertToNotebook({
      paperId,
      title: paper?.title || paperId,
      page: snap.page,
      color: "yellow",
      quote: snap.quote,
      note: "",
      bbox: snap.bbox,
    });
    setRightTab("nb");
  };

  const handleAskSelection = () => {
    if (!selectionPopup) return;
    setAttachedQuote({
      paper_id: paperId,
      page: selectionPopup.page,
      quote: selectionPopup.quote,
      bbox: selectionPopup.bbox,
    });
    setRightTab("qa");
    setQaUnreadPaperId(null);
    setSelectionPopup(null);
    window.getSelection()?.removeAllRanges();
  };

  const handleUpdateCard = async (card: MarginCard, patch: { color?: HighlightColor; note?: string }) => {
    const res = await v4Api.updateAnnotation(card.id, patch);
    setCards((prev) => prev.map((c) => (c.id === card.id ? { ...c, ...res.card } : c)));
  };

  const handleDeleteCard = async (cardId: string) => {
    await v4Api.deleteAnnotation(cardId);
    setCards((prev) => prev.filter((c) => c.id !== cardId));
  };

  const handleJumpCard = (card: MarginCard) => {
    setActiveCardId(card.id);
    scrollToPage(card.page, card.bbox?.[0]?.y0);
    if (card.bbox && card.bbox.length > 0) {
      focusSeqRef.current += 1;
      setFocusHighlight({ page: card.page, rects: card.bbox, nonce: focusSeqRef.current });
    }
  };

  const handleNotebookEditChange = (nextContent: string) => {
    const targetId = activeNotebook?.id || null;
    const targetTitle =
      activeNotebook?.title ||
      makeDefaultNotebookTitle(paper?.title || jumpTarget.paperTitle, notebooks);
    const targetProjectId = activeNotebook ? activeNotebook.project_id : projectId || null;
    const targetPaperId = activeNotebook ? activeNotebook.paper_id || null : paperId;
    const seq = ++nbSaveSeqRef.current;

    setNbDraft({
      docId: targetId,
      content: nextContent,
      extRev: notebookExternalSyncRevRef.current,
    });
    pendingNbSaveRef.current = {
      targetId,
      title: targetTitle,
      content: nextContent,
      projectId: targetProjectId,
      paperId: targetPaperId,
      seq,
    };

    if (nbSaveTimerRef.current) window.clearTimeout(nbSaveTimerRef.current);
    setNbSaving(true);
    nbSaveTimerRef.current = window.setTimeout(() => {
      nbSaveTimerRef.current = null;
      void flushPendingNotebookSave();
    }, 650);
  };

  const handleSelectSideNotebook = async (nextId: string) => {
    setNbMenuOpen(false);
    setCreateNbOpen(false);
    if (nextId === currentNbId) return;
    await flushPendingNotebookSave();
    setAdoptedNewNbId(null);
    onSelectNotebook(nextId);
  };

  const openCreateNotebookPopover = () => {
    setNbMenuOpen(false);
    setNewNbTitle(makeDefaultNotebookTitle(paper?.title || jumpTarget.paperTitle, notebooks));
    setCreateNbOpen(true);
  };

  const handleConfirmCreateSideNotebook = async () => {
    if (creatingNb) return;
    const cleanTitle =
      newNbTitle.trim() ||
      makeDefaultNotebookTitle(paper?.title || jumpTarget.paperTitle, notebooks);
    setCreatingNb(true);
    try {
      await flushPendingNotebookSave();
      const res = await v4Api.saveNotebook({
        id: null,
        title: cleanTitle,
        content: "",
        project_id: projectId || null,
        paper_id: paperId,
      });
      setAdoptedNewNbId(null);
      setNbDraft({
        docId: res.notebook.id,
        content: "",
        extRev: notebookExternalSyncRevRef.current,
      });
      setCreateNbOpen(false);
      onNotebooksChanged(res.notebook, { select: true });
      onShowToast("已新建笔记");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "新建笔记失败");
    } finally {
      setCreatingNb(false);
    }
  };

  const confirmDeleteSideNotebook = async () => {
    if (!deleteNbTarget || deletingNb) return;
    const target = deleteNbTarget;
    setDeletingNb(true);
    deletedNbIdsRef.current.add(target.id);
    if (pendingNbSaveRef.current?.targetId === target.id) {
      if (nbSaveTimerRef.current) {
        window.clearTimeout(nbSaveTimerRef.current);
        nbSaveTimerRef.current = null;
      }
      pendingNbSaveRef.current = null;
      nbSaveSeqRef.current += 1;
      setNbSaving(false);
    }
    try {
      await v4Api.deleteNotebook(target.id);
      if (target.id === activeNbIdRef.current) {
        setAdoptedNewNbId(null);
        setNbNewEpoch((n) => n + 1);
      }
      onNotebookDeleted(target.id);
      setDeleteNbTarget(null);
      onShowToast("已删除笔记");
    } catch (err) {
      deletedNbIdsRef.current.delete(target.id);
      onShowToast(err instanceof Error ? err.message : "删除失败");
    } finally {
      setDeletingNb(false);
    }
  };

  const handleUploadAttachPdf = async (file: File) => {
    setUploadingPdf(true);
    try {
      await v4Api.attachFulltext(paperId, file);
      await v4Api.fastIndexPaper(paperId).catch(() => {});
      refreshPaperData();
      onShowToast("已上传 PDF");
    } finally {
      setUploadingPdf(false);
    }
  };

  const handleRetryFetchPdf = async () => {
    if (retryingPdf) return;
    setRetryingPdf(true);
    try {
      await v4Api.fastIndexPaper(paperId);
      onShowToast("已提交后台获取 PDF，稍后刷新即可阅读");
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "提交获取失败");
    } finally {
      setRetryingPdf(false);
    }
  };

  const paperOfficialLink = paper ? getPaperOfficialLink(paper) : null;
  const canRetryPaperPdf = Boolean(paper && !hasLocalPdf && (paper.pdf_urls?.length ?? 0) > 0);

  const rawFullText = paper?.full_text || null;
  const fallbackFullText = useMemo(() => {
    if (!rawFullText) return null;
    const prefix = `/api/papers/${encodeURIComponent(paperId)}/asset/images/`;
    return rawFullText.replace(/\]\(images\//g, `](${prefix}`);
  }, [rawFullText, paperId]);

  const visibleCards = useMemo(
    () => (colorFilter === "all" ? cards : cards.filter((c) => c.color === colorFilter)),
    [cards, colorFilter],
  );

  const cardsByPage = useMemo(() => {
    const map = new Map<number, MarginCard[]>();
    for (const c of visibleCards) {
      const list = map.get(c.page) || [];
      list.push(c);
      map.set(c.page, list);
    }
    return map;
  }, [visibleCards]);

  return (
    <div className="flex flex-col h-full w-full overflow-hidden" style={{ background: "var(--bg-canvas)" }}>
      {/* 顶部极简工具栏（Zotero 7 风格） */}
      <header
        className="h-12 px-4 border-b flex items-center justify-between gap-3 shrink-0"
        style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={() => void flushPendingNotebookSave().finally(() => onBack())}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs pd-row-hover cursor-pointer shrink-0"
            style={{ color: "var(--ink-secondary)" }}
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            返回
          </button>
          <button
            type="button"
            onClick={() => setLeftOpen((v) => !v)}
            className="p-1.5 rounded-lg pd-row-hover cursor-pointer shrink-0"
            style={{ color: "var(--ink-secondary)", background: leftOpen ? "var(--bg-active)" : undefined }}
            title="目录"
          >
            <PanelLeft className="w-4 h-4" />
          </button>
          <h1 className="text-[13.5px] font-medium truncate" title={paper?.title || jumpTarget.paperTitle || paperId}>
            {paper?.title || jumpTarget.paperTitle || "加载中…"}
          </h1>
        </div>

        <div className="flex items-center gap-3 shrink-0">
          {numPages > 0 && (
            <div className="hidden md:flex items-center gap-1.5 text-xs" style={{ color: "var(--ink-secondary)" }}>
              <button
                type="button"
                onClick={() => setScale((s) => Math.max(0.75, Number((s - 0.1).toFixed(2))))}
                className="p-1 rounded-md border cursor-pointer pd-row-hover"
                style={{ borderColor: "var(--border-subtle)" }}
                title="缩小"
              >
                <ZoomOut className="w-3.5 h-3.5" />
              </button>
              <span className="w-10 text-center tabular-nums">{Math.round(scale * 100)}%</span>
              <button
                type="button"
                onClick={() => setScale((s) => Math.min(2.0, Number((s + 0.1).toFixed(2))))}
                className="p-1 rounded-md border cursor-pointer pd-row-hover"
                style={{ borderColor: "var(--border-subtle)" }}
                title="放大"
              >
                <ZoomIn className="w-3.5 h-3.5" />
              </button>

              <span className="mx-1 opacity-25">|</span>

              <button
                type="button"
                onClick={() => scrollToPage(Math.max(1, currentPage - 1))}
                disabled={currentPage <= 1}
                className="p-1 rounded-md border disabled:opacity-35 cursor-pointer pd-row-hover"
                style={{ borderColor: "var(--border-subtle)" }}
                title="上一页"
              >
                <ChevronLeft className="w-3.5 h-3.5" />
              </button>
              {editingPage ? (
                <form
                  className="inline-flex items-center gap-1 px-1"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const parsed = Number.parseInt(pageInput, 10);
                    if (Number.isFinite(parsed)) {
                      scrollToPage(Math.max(1, Math.min(numPages, parsed)));
                    }
                    setEditingPage(false);
                  }}
                >
                  <input
                    autoFocus
                    inputMode="numeric"
                    value={pageInput}
                    onChange={(e) => setPageInput(e.target.value.replace(/[^\d]/g, ""))}
                    onBlur={() => setEditingPage(false)}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") setEditingPage(false);
                    }}
                    className="w-10 text-center tabular-nums rounded border px-1 py-0.5 text-xs outline-none"
                    style={{
                      background: "var(--bg-canvas)",
                      borderColor: "var(--border-strong)",
                      color: "var(--ink-primary)",
                    }}
                    aria-label="跳转页码"
                  />
                  <span className="tabular-nums opacity-65">/ {numPages}</span>
                </form>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setPageInput(String(currentPage));
                    setEditingPage(true);
                  }}
                  className="px-1.5 py-0.5 rounded-md tabular-nums whitespace-nowrap pd-row-hover cursor-pointer"
                  title="点击输入页码快速跳转"
                >
                  {currentPage} / {numPages}
                </button>
              )}
              <button
                type="button"
                onClick={() => scrollToPage(Math.min(numPages, currentPage + 1))}
                disabled={currentPage >= numPages}
                className="p-1 rounded-md border disabled:opacity-35 cursor-pointer pd-row-hover"
                style={{ borderColor: "var(--border-subtle)" }}
                title="下一页"
              >
                <ChevronRight className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {/* 右侧三模式切换：高亮批注 / 阅读笔记 / 论文问答 */}
          <div className="pd-seg-wrap">
            <button
              type="button"
              onClick={() => setRightTab("hl")}
              className={`pd-seg-btn ${rightTab === "hl" ? "is-active" : ""}`}
            >
              高亮批注 ({cards.length})
            </button>
            <button
              type="button"
              onClick={() => setRightTab("nb")}
              className={`pd-seg-btn ${rightTab === "nb" ? "is-active" : ""}`}
            >
              阅读笔记
            </button>
            <button
              type="button"
              onClick={() => {
                setRightTab("qa");
                setQaUnreadPaperId(null);
              }}
              className={`pd-seg-btn inline-flex items-center gap-1.5 ${rightTab === "qa" ? "is-active" : ""}`}
            >
              <span>论文问答</span>
              {qaStreaming ? (
                <Loader2 className="w-3 h-3 animate-spin" style={{ color: "var(--accent)" }} />
              ) : qaUnread && rightTab !== "qa" ? (
                <span className="w-1.5 h-1.5 rounded-full" style={{ background: "var(--accent)" }} title="AI 已回复" />
              ) : null}
            </button>
          </div>
        </div>
      </header>

      <div className="flex-1 flex min-h-0 overflow-hidden">
        {/* 可折叠左栏：章节目录 + 同课题切篇 */}
        {leftOpen && (
          <aside
            className="w-56 border-r flex flex-col shrink-0 overflow-y-auto p-3 space-y-5 text-xs"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
          >
            <div>
              <div className="flex items-center gap-1.5 font-medium mb-2 px-1" style={{ color: "var(--ink-secondary)" }}>
                <ListTree className="w-3.5 h-3.5" />
                目录
              </div>
              {layout?.toc && layout.toc.length > 0 ? (
                <div className="space-y-0.5">
                  {layout.toc.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => scrollToPage(item.page, item.y0)}
                      className="w-full text-left px-2 py-1.5 rounded-lg flex items-center justify-between gap-2 pd-row-hover cursor-pointer"
                      style={{
                        paddingLeft: `${8 + (Math.min(3, item.level) - 1) * 10}px`,
                        background: currentPage === item.page ? "var(--bg-active)" : undefined,
                      }}
                    >
                      <span className="truncate">{item.title}</span>
                      <span className="text-[10px] opacity-55 shrink-0">{item.page}</span>
                    </button>
                  ))}
                </div>
              ) : numPages > 0 ? (
                <div className="grid grid-cols-4 gap-1 px-1">
                  {Array.from({ length: numPages }, (_, i) => i + 1).map((p) => (
                    <button
                      key={p}
                      type="button"
                      onClick={() => scrollToPage(p)}
                      className="py-1 rounded-md border text-center cursor-pointer pd-row-hover"
                      style={{
                        borderColor: "var(--border-subtle)",
                        background: currentPage === p ? "var(--bg-active)" : undefined,
                      }}
                    >
                      {p}
                    </button>
                  ))}
                </div>
              ) : (
                <div className="px-2" style={{ color: "var(--ink-muted)" }}>
                  暂无目录
                </div>
              )}
            </div>

            {peerPapers.length > 1 && (
              <div>
                <div className="flex items-center gap-1.5 font-medium mb-2 px-1" style={{ color: "var(--ink-secondary)" }}>
                  <BookOpen className="w-3.5 h-3.5" />
                  同课题论文 ({peerPapers.length})
                </div>
                <div className="space-y-0.5">
                  {peerPapers.map((p) => (
                    <button
                      key={p.source_id}
                      type="button"
                      onClick={() =>
                        onSelectPaper({
                          paperId: p.source_id,
                          page: 1,
                          projectId,
                          paperTitle: p.title,
                          hasLocalPdf: p.has_local_file && p.local_file_type === "pdf",
                          nonce: Date.now(),
                        })
                      }
                      className="w-full text-left px-2 py-1.5 rounded-lg pd-row-hover cursor-pointer"
                      style={{
                        background: p.source_id === paperId ? "var(--bg-active)" : undefined,
                        fontWeight: p.source_id === paperId ? 500 : 400,
                      }}
                    >
                      <div className="line-clamp-2 leading-snug">{p.title}</div>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </aside>
        )}

        {/* 中栏：高清 PDF 原文渲染 */}
        <main
          ref={viewerRef}
          onMouseUp={handleMouseUp}
          className="flex-1 overflow-auto relative"
          style={{ background: "var(--bg-pdf)" }}
        >
          {pdfDoc && numPages > 0 ? (
            <div className="py-6 px-4 flex flex-col items-center gap-5">
              {Array.from({ length: numPages }, (_, idx) => idx + 1).map((pageNum) => (
                <PdfPageCanvas
                  key={`${paperId}-${pageNum}`}
                  pdfDoc={pdfDoc}
                  pageNum={pageNum}
                  initialPage={jumpTarget.page || 1}
                  scale={scale}
                  cards={cardsByPage.get(pageNum) || []}
                  activeCardId={activeCardId}
                  focusRects={focusHighlight?.page === pageNum ? focusHighlight.rects : []}
                  focusNonce={focusHighlight?.page === pageNum ? focusHighlight.nonce : 0}
                  registerPageRef={(el) => {
                    if (el) pageNodesRef.current.set(pageNum, el);
                    else pageNodesRef.current.delete(pageNum);
                  }}
                  onClickHighlight={(c) => {
                    setActiveCardId(c.id);
                    setRightTab("hl");
                  }}
                />
              ))}
            </div>
          ) : (hasLocalPdf && !pdfError) || (loadingMeta && !hasLocalPdf) ? (
            <div className="h-full flex items-center justify-center gap-2 text-xs" style={{ color: "var(--ink-muted)" }}>
              <Loader2 className="w-4 h-4 animate-spin" />
              正在加载 PDF…
            </div>
          ) : (
            /* 无本地 PDF 时平滑显示摘要/文本 + 补传入口 */
            <div className="max-w-3xl mx-auto my-6 px-5">
              <div className="v4-surface rounded-2xl p-7 space-y-5" data-pdf-page="1">
                <div
                  className="rounded-xl px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs"
                  style={{ background: "var(--bg-subtle)" }}
                >
                  <div className="flex items-start gap-2 min-w-0 flex-1" style={{ color: "var(--ink-secondary)" }}>
                    <FileText className="w-4 h-4 shrink-0 mt-0.5" />
                    <span className="break-words min-w-0">
                      {pdfError || "当前暂无本地 PDF，可在此阅读文本或补传原版 PDF。"}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {paperOfficialLink && (
                      <a
                        href={paperOfficialLink.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border font-medium pd-row-hover"
                        style={{
                          background: "var(--bg-surface)",
                          borderColor: "var(--border-strong)",
                          color: "var(--accent)",
                        }}
                        title={`前往${paperOfficialLink.label}下载原版 PDF`}
                      >
                        <ExternalLink className="w-3.5 h-3.5" />
                        {/^[A-Za-z]/.test(paperOfficialLink.label)
                          ? `打开 ${paperOfficialLink.label}`
                          : `打开${paperOfficialLink.label}`}
                      </a>
                    )}
                    {canRetryPaperPdf && (
                      <button
                        type="button"
                        disabled={retryingPdf}
                        onClick={() => void handleRetryFetchPdf()}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border font-medium cursor-pointer pd-row-hover disabled:opacity-50"
                        style={{
                          background: "var(--bg-surface)",
                          borderColor: "var(--border-strong)",
                          color: "var(--ink-primary)",
                        }}
                      >
                        {retryingPdf ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
                        尝试自动获取
                      </button>
                    )}
                    <label className="pd-btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-medium shrink-0">
                      {uploadingPdf ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                      补传 PDF
                      <input
                        type="file"
                        accept=".pdf"
                        className="hidden"
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          if (f) void handleUploadAttachPdf(f);
                          e.target.value = "";
                        }}
                      />
                    </label>
                  </div>
                </div>

                <div>
                  <h2 className="text-xl font-semibold leading-snug">{paper?.title || jumpTarget.paperTitle}</h2>
                  <div className="text-xs mt-1.5" style={{ color: "var(--ink-muted)" }}>
                    {paper?.authors?.join(", ")} {paper?.year ? `· ${paper.year}` : ""}
                  </div>
                </div>

                {fallbackFullText ? (
                  <RichMarkdown content={fallbackFullText} />
                ) : paper?.abstract ? (
                  <p className="text-sm leading-relaxed">{paper.abstract}</p>
                ) : (
                  <div className="text-xs py-8 text-center" style={{ color: "var(--ink-muted)" }}>
                    暂无正文，请上传 PDF。
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 划词极简暗色浮条（三色高亮 | 插入笔记 · 问 AI） */}
          {selectionPopup && (
            <div
              onMouseDown={(e) => e.preventDefault()}
              className="v4-fade-in fixed z-50 -translate-x-1/2 -translate-y-full rounded-xl bg-zinc-900 text-white shadow-xl px-2.5 py-1.5 flex items-center gap-1.5 text-xs"
              style={{ left: selectionPopup.x, top: selectionPopup.y }}
            >
              {(["yellow", "blue", "red"] as HighlightColor[]).map((c) => (
                <button
                  key={c}
                  type="button"
                  onClick={() => void handleQuickHighlight(c)}
                  className="w-5 h-5 rounded-full flex items-center justify-center hover:scale-110 transition-transform cursor-pointer"
                  title={COLOR_META[c].label}
                >
                  <span className="w-3.5 h-3.5 rounded-full" style={{ background: COLOR_META[c].dot }} />
                </button>
              ))}
              <span className="mx-1 opacity-25">|</span>
              <button
                type="button"
                onClick={() => void handleSelectionInsertToNotebook()}
                className="px-1.5 py-0.5 rounded hover:bg-white/10 cursor-pointer"
              >
                插入笔记
              </button>
              <span className="opacity-25">·</span>
              <button
                type="button"
                onClick={handleAskSelection}
                className="px-1.5 py-0.5 rounded hover:bg-white/10 cursor-pointer"
              >
                问 AI
              </button>
            </div>
          )}
        </main>

        {/* 右侧栏：高亮批注流 / 边读边写笔记本 / 问这篇（CSS 显隐保活，切 Tab 不中断流式生成） */}
        <aside
          className={`${
            rightTab === "nb" ? (nbWide ? "w-[50%] min-w-[460px]" : "w-[400px]") : "w-[340px]"
          } border-l flex flex-col shrink-0 overflow-hidden transition-[width] duration-150`}
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
        >
          {/* 模式 1：Zotero 7 式高亮批注卡片流 */}
          <div className={rightTab === "hl" ? "flex flex-col h-full min-h-0" : "hidden"}>
            {cards.length > 0 && (
              <div className="px-3.5 py-2.5 border-b flex items-center gap-1 text-xs shrink-0" style={{ borderColor: "var(--border-subtle)" }}>
                {(["all", "yellow", "blue", "red"] as const).map((k) => {
                  const active = colorFilter === k;
                  return (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setColorFilter(k)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg cursor-pointer pd-row-hover"
                      style={{
                        background: active ? "var(--bg-active)" : undefined,
                        color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                      }}
                    >
                      {k !== "all" && <span className="w-2 h-2 rounded-full" style={{ background: COLOR_META[k].dot }} />}
                      {k === "all" ? "全部" : COLOR_META[k].label}
                    </button>
                  );
                })}
              </div>
            )}

            <div className="flex-1 overflow-y-auto p-3.5 space-y-3 text-xs">
              {visibleCards.length === 0 ? (
                <div className="py-16 text-center space-y-1.5" style={{ color: "var(--ink-muted)" }}>
                  <div>暂无高亮批注</div>
                  <div className="text-[11px]">在左侧 PDF 中划选文字即可添加</div>
                </div>
              ) : (
                visibleCards.map((c) => (
                  <HighlightNoteCard
                    key={c.id}
                    card={c}
                    isActive={activeCardId === c.id}
                    onFocus={() => handleJumpCard(c)}
                    onUpdate={(patch) => void handleUpdateCard(c, patch)}
                    onDelete={() => void handleDeleteCard(c.id)}
                    onInsertToNotebook={() => {
                      void flushPendingNotebookSave().then(() =>
                        onInsertToNotebook({
                          paperId,
                          title: paper?.title || paperId,
                          page: c.page,
                          color: c.color,
                          quote: c.quote || c.note,
                          note: c.quote ? c.note : "",
                          bbox: c.bbox,
                        }),
                      );
                    }}
                  />
                ))
              )}
            </div>
          </div>

          {/* 模式 2：边读边写连续纸面笔记本 */}
          <div className={rightTab === "nb" ? "flex flex-col h-full min-h-0" : "hidden"}>
            <div
              className="px-3.5 py-2.5 border-b flex items-center justify-between gap-2 text-xs shrink-0"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              <div ref={nbPickerRef} className="relative flex items-center gap-1 min-w-0 flex-1">
                <button
                  type="button"
                  onClick={() => {
                    setCreateNbOpen(false);
                    setNbMenuOpen((v) => !v);
                  }}
                  className="max-w-[190px] min-w-0 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs font-medium pd-row-hover cursor-pointer"
                  style={{
                    borderColor: nbMenuOpen ? "var(--border-strong)" : "var(--border-subtle)",
                    background: nbMenuOpen ? "var(--bg-subtle)" : "transparent",
                    color: "var(--ink-primary)",
                  }}
                  title={activeNotebook?.title || "选择或管理笔记"}
                  aria-expanded={nbMenuOpen}
                  aria-haspopup="listbox"
                >
                  <span className="truncate">{activeNotebook?.title || "新笔记"}</span>
                  <ChevronDown className="w-3.5 h-3.5 shrink-0 opacity-60" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    if (createNbOpen) setCreateNbOpen(false);
                    else openCreateNotebookPopover();
                  }}
                  className="p-1 rounded-lg pd-row-hover cursor-pointer shrink-0"
                  style={{
                    background: createNbOpen ? "var(--bg-active)" : undefined,
                    color: "var(--ink-secondary)",
                  }}
                  title="新建笔记"
                  aria-label="新建笔记"
                >
                  <Plus className="w-3.5 h-3.5" />
                </button>

                {/* 自定义笔记切换下拉框（支持直接删除不需要的笔记） */}
                {nbMenuOpen && (
                  <div
                    role="listbox"
                    className="v4-float v4-fade-in absolute left-0 top-full mt-1.5 w-72 max-w-[calc(100vw-2rem)] rounded-xl p-1.5 z-50"
                  >
                    <div
                      className="px-2.5 py-1.5 flex items-center justify-between text-[11px]"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      <span>研究笔记 ({notebooks.length})</span>
                      <button
                        type="button"
                        onClick={openCreateNotebookPopover}
                        className="inline-flex items-center gap-0.5 hover:underline cursor-pointer"
                        style={{ color: "var(--accent)" }}
                      >
                        <Plus className="w-3 h-3" />
                        新建
                      </button>
                    </div>

                    <div className="max-h-64 overflow-y-auto space-y-0.5 py-0.5">
                      {notebooks.length === 0 ? (
                        <div className="px-2.5 py-5 text-center text-[11px]" style={{ color: "var(--ink-muted)" }}>
                          暂无笔记，点击上方「新建」创建
                        </div>
                      ) : (
                        notebooks.map((nb) => {
                          const selected = nb.id === activeNotebook?.id;
                          const isEmpty = !nb.content?.trim();
                          return (
                            <div
                              key={nb.id}
                              role="option"
                              aria-selected={selected}
                              onClick={() => void handleSelectSideNotebook(nb.id)}
                              className="group flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg cursor-pointer pd-row-hover"
                              style={{
                                background: selected ? "var(--bg-active)" : undefined,
                                color: selected ? "var(--ink-primary)" : "var(--ink-secondary)",
                              }}
                            >
                              <div className="min-w-0 flex-1">
                                <div className={`text-xs truncate ${selected ? "font-medium" : ""}`} title={nb.title}>
                                  {nb.title}
                                </div>
                                <div className="text-[10.5px] truncate mt-0.5" style={{ color: "var(--ink-muted)" }}>
                                  {nb.updated_at ? nb.updated_at.slice(0, 10) : ""}
                                  {isEmpty ? " · 空白" : ""}
                                </div>
                              </div>
                              {selected && <Check className="w-3.5 h-3.5 shrink-0 opacity-70" />}
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setNbMenuOpen(false);
                                  setDeleteNbTarget(nb);
                                }}
                                className="p-1 rounded-md text-rose-500 opacity-45 group-hover:opacity-100 hover:bg-rose-500/10 cursor-pointer shrink-0 transition-opacity"
                                title="删除笔记"
                                aria-label={`删除笔记 ${nb.title}`}
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </div>
                )}

                {/* 点击 + 弹出轻量新建浮层，支持命名并避免误点产生重复空白笔记 */}
                {createNbOpen && (
                  <div className="v4-float v4-fade-in absolute left-0 top-full mt-1.5 w-72 max-w-[calc(100vw-2rem)] rounded-xl p-3 z-50 space-y-2.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium">新建笔记</span>
                      <button
                        type="button"
                        onClick={() => setCreateNbOpen(false)}
                        className="p-0.5 opacity-55 hover:opacity-100 cursor-pointer"
                        aria-label="关闭"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    <input
                      autoFocus
                      value={newNbTitle}
                      onChange={(e) => setNewNbTitle(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          void handleConfirmCreateSideNotebook();
                        } else if (e.key === "Escape") {
                          e.preventDefault();
                          setCreateNbOpen(false);
                        }
                      }}
                      placeholder="输入笔记标题…"
                      className="w-full px-2.5 py-1.5 rounded-lg border text-xs outline-none"
                      style={{
                        background: "var(--bg-canvas)",
                        borderColor: "var(--border-strong)",
                        color: "var(--ink-primary)",
                      }}
                    />
                    <div className="flex items-center justify-end gap-1.5 text-xs">
                      <button
                        type="button"
                        onClick={() => setCreateNbOpen(false)}
                        disabled={creatingNb}
                        className="px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover"
                        style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleConfirmCreateSideNotebook()}
                        disabled={creatingNb || !newNbTitle.trim()}
                        className="pd-btn-primary px-3 py-1 rounded-lg font-medium disabled:opacity-50"
                      >
                        {creatingNb ? "创建中…" : "创建"}
                      </button>
                    </div>
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2 shrink-0 whitespace-nowrap">
                {nbSaving && (
                  <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    保存中…
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => setNbWide((v) => !v)}
                  className="inline-flex items-center gap-1 px-1.5 py-1 rounded-md pd-row-hover cursor-pointer"
                  style={{ color: "var(--ink-secondary)" }}
                  title={nbWide ? "恢复默认宽度" : "加宽对照阅读"}
                >
                  {nbWide ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
                  <span>{nbWide ? "还原" : "宽屏"}</span>
                </button>
                <button
                  type="button"
                  onClick={() =>
                    void flushPendingNotebookSave().finally(() =>
                      onOpenFullscreenNotes(activeNotebook?.id || null, {
                        title: paper?.title || jumpTarget.paperTitle || paperId,
                        page: currentPage,
                      }),
                    )
                  }
                  className="inline-flex items-center gap-1 hover:underline cursor-pointer"
                  style={{ color: "var(--accent)" }}
                  title="在研究笔记页打开（可随时返回阅读）"
                >
                  全屏编辑
                  <ExternalLink className="w-3 h-3" />
                </button>
              </div>
            </div>

            <NotebookEditor
              key={editorMountKey}
              docId={activeNotebookKey}
              content={effectiveNbContent}
              externalSyncKey={`${notebookExternalSyncRev}`}
              onChange={handleNotebookEditChange}
              onOpenReader={(t) => {
                if (t.paperId === paperId) {
                  scrollToPage(t.page || 1, t.bbox?.[0]?.y0);
                  if (t.bbox?.length) setFocusHighlight({ page: t.page || 1, rects: t.bbox, nonce: Date.now() });
                } else {
                  onSelectPaper(t);
                }
              }}
              compact
              projectId={projectId || null}
            />
          </div>

          {/* 模式 3：针对这篇论文提问（切换 Tab 保活不中断生成，重新打开自动恢复本篇最近对话） */}
          <div className={rightTab === "qa" ? "flex flex-col h-full min-h-0" : "hidden"}>
            <ChatView
              key={paperId}
              projectId={projectId || null}
              paperIds={[paperId]}
              mode="reader"
              compact
              visible={rightTab === "qa"}
              autoLoadLatest
              selectedQuote={attachedQuote}
              onClearSelectedQuote={() => setAttachedQuote(null)}
              activeModel={activeModel}
              models={models}
              onSwitchModel={onSwitchModel}
              onOpenSettings={onOpenSettings}
              onStreamingChange={(busy) => setQaStreamingPaperId(busy ? paperId : null)}
              onReplyFinished={() => {
                if (rightTabRef.current !== "qa") setQaUnreadPaperId(paperId);
              }}
              onJumpToCitation={(t) => {
                if (t.paperId === paperId) {
                  scrollToPage(t.page || 1, t.bbox?.[0]?.y0);
                  if (t.bbox?.length) setFocusHighlight({ page: t.page || 1, rects: t.bbox, nonce: Date.now() });
                } else {
                  onSelectPaper(t);
                }
              }}
              onOpenNotebook={(nbId) => {
                void handleSelectSideNotebook(nbId);
                setRightTab("nb");
              }}
              onNotebookMutated={(act, undone) => {
                if (pendingNbSaveRef.current?.targetId === act.notebook_id) {
                  if (nbSaveTimerRef.current) {
                    window.clearTimeout(nbSaveTimerRef.current);
                    nbSaveTimerRef.current = null;
                  }
                  pendingNbSaveRef.current = null;
                  nbSaveSeqRef.current += 1;
                  setNbSaving(false);
                }
                onNotebookMutated?.(act, undone);
              }}
              onPinAnswerToNotebook={(answerText) => {
                void flushPendingNotebookSave().then(() =>
                  onInsertToNotebook({
                    paperId,
                    title: paper?.title || paperId,
                    page: currentPage,
                    color: "blue",
                    quote: answerText.slice(0, 1200),
                    note: "",
                    sourceLabel: `问答摘录 · ${paper?.title || ""}`,
                  }),
                );
              }}
            />
          </div>
        </aside>
      </div>

      <ConfirmDialog
        open={Boolean(deleteNbTarget)}
        title="删除笔记"
        description={`确认删除笔记「${deleteNbTarget?.title || "未命名笔记"}」吗？`}
        hint="删除后无法恢复。"
        confirmLabel="确认删除"
        busy={deletingNb}
        onConfirm={confirmDeleteSideNotebook}
        onCancel={() => setDeleteNbTarget(null)}
      />
    </div>
  );
}

/** Zotero 7 式高亮卡片：免弹窗、点击直接输入批注，失焦自动保存 */
function HighlightNoteCard({
  card,
  isActive,
  onFocus,
  onUpdate,
  onDelete,
  onInsertToNotebook,
}: {
  card: MarginCard;
  isActive: boolean;
  onFocus: () => void;
  onUpdate: (patch: { color?: HighlightColor; note?: string }) => void;
  onDelete: () => void;
  onInsertToNotebook: () => void;
}) {
  const [draftNote, setDraftNote] = useState(card.note);
  const meta = COLOR_META[card.color] || COLOR_META.yellow;

  const commitNote = () => {
    if (draftNote !== card.note) onUpdate({ note: draftNote });
  };

  return (
    <div
      className="rounded-xl border p-3 space-y-2 transition-all"
      style={{
        background: "var(--bg-subtle)",
        borderColor: isActive ? meta.border : "var(--border-subtle)",
        borderLeftWidth: "3.5px",
        borderLeftColor: meta.border,
      }}
    >
      <div className="flex items-center justify-between gap-2 text-[11px]" style={{ color: "var(--ink-muted)" }}>
        <button type="button" onClick={onFocus} className="hover:underline cursor-pointer">
          第 {card.page} 页 · {meta.label}
        </button>
        <div className="flex items-center gap-1.5">
          {(["yellow", "blue", "red"] as HighlightColor[]).map((c) =>
            c !== card.color ? (
              <button
                key={c}
                type="button"
                onClick={() => onUpdate({ color: c })}
                className="w-3 h-3 rounded-full opacity-45 hover:opacity-100 cursor-pointer"
                style={{ background: COLOR_META[c].dot }}
                title={COLOR_META[c].label}
              />
            ) : null,
          )}
          <button
            type="button"
            onClick={onInsertToNotebook}
            className="hover:underline cursor-pointer"
            style={{ color: "var(--accent)" }}
          >
            插入笔记 ↗
          </button>
          <button
            type="button"
            onClick={onDelete}
            className="p-0.5 text-rose-500 opacity-65 hover:opacity-100 cursor-pointer"
            title="删除"
          >
            <Trash2 className="w-3 h-3" />
          </button>
        </div>
      </div>

      {card.quote && (
        <div
          onClick={onFocus}
          className="text-[12.5px] italic leading-relaxed line-clamp-4 cursor-pointer"
          style={{ color: "var(--ink-primary)" }}
        >
          “{card.quote}”
        </div>
      )}

      <input
        value={draftNote}
        onChange={(e) => setDraftNote(e.target.value)}
        onBlur={commitNote}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.currentTarget.blur();
          }
        }}
        placeholder="点击直接补充批注…"
        className="w-full rounded-lg border px-2.5 py-1.5 text-xs outline-none"
        style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
      />
    </div>
  );
}

/** 单页 PDF Canvas + 官方原生 TextLayer + 高亮叠加层 */
function PdfPageCanvas({
  pdfDoc,
  pageNum,
  initialPage,
  scale,
  cards,
  activeCardId,
  focusRects,
  focusNonce,
  registerPageRef,
  onClickHighlight,
}: {
  pdfDoc: pdfjsLib.PDFDocumentProxy;
  pageNum: number;
  initialPage: number;
  scale: number;
  cards: MarginCard[];
  activeCardId: string | null;
  focusRects: BBoxRect[];
  focusNonce: number;
  registerPageRef: (el: HTMLDivElement | null) => void;
  onClickHighlight: (card: MarginCard) => void;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const textLayerRef = useRef<HTMLDivElement | null>(null);
  const [dims, setDims] = useState<{ w: number; h: number }>({ w: 660, h: 880 });
  const [intersected, setIntersected] = useState(() => Math.abs(pageNum - initialPage) <= 1);
  const visible = intersected || focusRects.length > 0;

  useEffect(() => {
    const node = hostRef.current;
    if (!node || visible) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) setIntersected(true);
      },
      { rootMargin: "500px 0px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [visible]);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    let renderTask: pdfjsLib.RenderTask | null = null;
    let textLayerInstance: pdfjsLib.TextLayer | null = null;

    pdfDoc
      .getPage(pageNum)
      .then(async (page) => {
        if (cancelled) return;
        const viewport = page.getViewport({ scale });
        setDims({ w: Math.round(viewport.width), h: Math.round(viewport.height) });

        const canvas = canvasRef.current;
        if (!canvas) return;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = Math.floor(viewport.width * dpr);
        canvas.height = Math.floor(viewport.height * dpr);
        canvas.style.width = `${viewport.width}px`;
        canvas.style.height = `${viewport.height}px`;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

        renderTask = page.render({ canvasContext: ctx, viewport, canvas });
        await renderTask.promise;
        if (cancelled) return;

        const tl = textLayerRef.current;
        if (tl) {
          tl.replaceChildren();
          tl.style.setProperty("--total-scale-factor", String(viewport.scale));
          tl.style.setProperty("--scale-round-x", "1px");
          tl.style.setProperty("--scale-round-y", "1px");
          textLayerInstance = new pdfjsLib.TextLayer({
            textContentSource: page.streamTextContent(),
            container: tl,
            viewport,
          });
          await textLayerInstance.render();
        }
      })
      .catch(() => {});

    return () => {
      cancelled = true;
      try {
        renderTask?.cancel();
      } catch {
        // ignore
      }
      try {
        textLayerInstance?.cancel();
      } catch {
        // ignore
      }
    };
  }, [pdfDoc, pageNum, scale, visible]);

  const handlePageClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return;
    const node = hostRef.current;
    if (!node || cards.length === 0) return;
    const rect = node.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = (e.clientX - rect.left) / rect.width;
    const ny = (e.clientY - rect.top) / rect.height;
    const pad = 0.006;
    const hit = cards.find((c) =>
      (c.bbox || []).some((r) => nx >= r.x0 - pad && nx <= r.x1 + pad && ny >= r.y0 - pad && ny <= r.y1 + pad),
    );
    if (hit) onClickHighlight(hit);
  };

  return (
    <div
      ref={(el) => {
        hostRef.current = el;
        registerPageRef(el);
      }}
      onClick={handlePageClick}
      data-pdf-page={pageNum}
      className="relative bg-white rounded-md shadow-md overflow-hidden select-text shrink-0"
      style={{ width: `${dims.w}px`, height: `${dims.h}px` }}
    >
      <canvas ref={canvasRef} className="block" />

      <div className="absolute inset-0 pointer-events-none z-[1]">
        {cards.map((card) => {
          const meta = COLOR_META[card.color] || COLOR_META.yellow;
          const isAct = activeCardId === card.id;
          return (card.bbox || []).map((r, idx) => (
            <div
              key={`${card.id}-${idx}`}
              className="absolute rounded-[2px] transition-all"
              style={{
                left: `${r.x0 * 100}%`,
                top: `${r.y0 * 100}%`,
                width: `${Math.max(0.5, (r.x1 - r.x0) * 100)}%`,
                height: `${Math.max(0.5, (r.y1 - r.y0) * 100)}%`,
                background: meta.bg,
                borderBottom: `1.5px solid ${meta.border}`,
                outline: isAct ? `2px solid ${meta.border}` : "none",
              }}
            />
          ));
        })}

        {focusRects.map((r, idx) => (
          <div
            key={`focus-${focusNonce}-${idx}`}
            className="absolute v4-bbox-focus pointer-events-none"
            style={{
              left: `${Math.max(0, r.x0 * 100 - 0.3)}%`,
              top: `${Math.max(0, r.y0 * 100 - 0.2)}%`,
              width: `${Math.min(100, (r.x1 - r.x0) * 100 + 0.6)}%`,
              height: `${Math.min(100, (r.y1 - r.y0) * 100 + 0.4)}%`,
            }}
          />
        ))}
      </div>

      <div ref={textLayerRef} className="textLayer" />

      <div className="absolute bottom-1.5 right-2.5 z-[3] text-[10px] px-1.5 py-0.5 rounded bg-black/5 text-zinc-500 pointer-events-none">
        {pageNum}
      </div>
    </div>
  );
}
