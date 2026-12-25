import { useState, useRef } from "react";
import { motion } from "framer-motion";
import { Upload, Loader2, AlertCircle, ChevronRight, ChevronDown } from "lucide-react";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { proxyImageUrl } from "../lib/api";
import { useParseStore, extractLinks } from "../store/parseStore";
import { useToastStore } from "../store/toastStore";
import { useUiInputStore } from "../store/uiInputStore";
import { HeroSection, HeroActions, HeroChip, HeroTextarea, ParseButton } from "../components/app/Hero";
import { resultItemVariants } from "../lib/motion";
import { toUserMessage } from "../lib/errorMessage";

/** ISO8601 时间戳 → 短格式展示 */
function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    const month = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    const hours = String(d.getHours()).padStart(2, "0");
    const minutes = String(d.getMinutes()).padStart(2, "0");
    return `${month}-${day} ${hours}:${minutes}`;
  } catch {
    return iso;
  }
}

export default function BatchFetchPage() {
  const { batchLinks: links, setBatchLinks: setLinks } = useUiInputStore();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  /** 图文项内图片勾选：条目位置 index → 选中的图片索引数组 */
  const [imageSelection, setImageSelection] = useState<Map<number, number[]>>(new Map());
  const fileInputRef = useRef<HTMLInputElement>(null);

  const {
    batchResults: parsed,
    batchLoading: loading,
    batchError: error,
    retryingItems,
    parseUrls,
    retryItems,
    clearBatch,
    removeBatchItems,
    downloadSelected,
  } = useParseStore();

  const { addToast } = useToastStore();
  // 当前所有失败项的索引（渲染用）
  const failedIndices = parsed.map((item, i) => (item.error ? i : -1)).filter((i) => i >= 0);

  const handleParse = async () => {
    const urls = extractLinks(links);
    if (urls.length === 0) return;
    setSelected(new Set());
    const beforeCount = useParseStore.getState().batchResults.length;
    await parseUrls(urls);
    const state = useParseStore.getState();
    // 整批 API 异常（batchError 非空）：保留输入，不清空
    if (state.batchError) return;
    // 本次新增结果可能多于输入条数（合集会展开为多条作品）
    const added = state.batchResults.slice(beforeCount);
    const failedCount = added.filter((item) => item.error).length;
    if (failedCount > 0) {
      // 有失败项：保留输入，提示可重试
      addToast(`${failedCount} 条解析失败，输入内容已保留可重试`, "warning");
    } else {
      // 全部成功才自动清空输入框 (issue-8)
      setLinks("");
    }
  };

  /** 重试单个失败项：原位替换该条结果 */
  const handleRetryItem = async (index: number) => {
    try {
      await retryItems([index]);
      const updated = useParseStore.getState().batchResults[index];
      if (updated?.error) {
        addToast(`该链接仍解析失败：${toUserMessage(updated.error, "链接解析失败")}`, "error");
      } else {
        addToast("重试成功", "success");
      }
    } catch (e) {
      addToast(toUserMessage(e, "重试解析失败"), "error");
    }
  };

  /** 一键重试所有失败项 */
  const handleRetryAllFailed = async () => {
    if (failedIndices.length === 0) return;
    await retryItems(failedIndices);
    const state = useParseStore.getState();
    const remaining = failedIndices.filter((idx) => state.batchResults[idx]?.error);
    if (remaining.length === 0) {
      addToast("全部失败项重试成功", "success");
    } else {
      addToast(`${remaining.length} 项仍解析失败，可再次重试`, "warning");
    }
  };
  const handleFileImport = () => {
    fileInputRef.current?.click();
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    setLinks(links ? `${links}\n${text}` : text);
    e.target.value = "";
  };

  const toggleSelect = (index: number) => {
    const next = new Set(selected);
    const nextImgSel = new Map(imageSelection);
    if (next.has(index)) {
      next.delete(index);
      nextImgSel.delete(index);
    } else {
      next.add(index);
      const item = parsed[index];
      // 图文默认全选其图片；其他类型无图片选择
      if (item?.type === "image_set" && item.imageUrls?.length) {
        nextImgSel.set(index, item.imageUrls.map((_, imgIdx) => imgIdx));
      }
    }
    setSelected(next);
    setImageSelection(nextImgSel);
  };

  const toggleAll = () => {
    if (!parsed) return;
    if (selected.size === parsed.length) {
      setSelected(new Set());
      setImageSelection(new Map());
    } else {
      const nextImgSel = new Map<number, number[]>();
      parsed.forEach((item, i) => {
        if (item.type === "image_set" && item.imageUrls?.length && !item.error) {
          nextImgSel.set(i, item.imageUrls.map((_, imgIdx) => imgIdx));
        }
      });
      setSelected(new Set(parsed.map((_, i) => i)));
      setImageSelection(nextImgSel);
    }
  };

  /** 切换图文项内单张图片的勾选 */
  const toggleImage = (itemIndex: number, imageIdx: number) => {
    const item = parsed[itemIndex];
    if (!item) return;
    const nextImgSel = new Map(imageSelection);
    const current = new Set(nextImgSel.get(itemIndex) ?? item.imageUrls?.map((_, i) => i) ?? []);
    const nextSelected = new Set(selected);
    if (current.has(imageIdx)) {
      current.delete(imageIdx);
    } else {
      current.add(imageIdx);
    }
    if (current.size === 0) {
      // 没有勾选任何图片则取消选中该条目
      nextImgSel.delete(itemIndex);
      nextSelected.delete(itemIndex);
    } else {
      nextImgSel.set(itemIndex, [...current].sort((a, b) => a - b));
      nextSelected.add(itemIndex);
    }
    setImageSelection(nextImgSel);
    setSelected(nextSelected);
  };

  const toggleExpand = (index: number) => {
    const next = new Set(expanded);
    if (next.has(index)) next.delete(index);
    else next.add(index);
    setExpanded(next);
  };

  const handleDownload = async () => {
    const items = selected.size === 0 ? [] : parsed.filter((_, i) => selected.has(i));
    if (items.length === 0) return;
    try {
      // 将按位置记录的图片选择转换为按 ParsedResult.index 记录
      const byItemIndex = new Map<number, number[]>();
      items.forEach((item) => {
        const arr = parsed.findIndex((p) => p === item);
        if (arr >= 0) {
          const sel = imageSelection.get(arr);
          if (sel) byItemIndex.set(item.index, sel);
        }
      });
      const enqueued = await downloadSelected(
        items,
        undefined,
        byItemIndex.size > 0 ? byItemIndex : undefined,
      );
      // 已入队下载的解析项从列表中移除
      if (enqueued.length > 0) {
        removeBatchItems(new Set(enqueued.map((i) => i.index)));
        addToast(`下载任务已创建（${enqueued.length} 项）`, "success");
      }
      // 清空选择
      setSelected(new Set());
      setImageSelection(new Map());
      setExpanded(new Set());
    } catch (e) {
      addToast(toUserMessage(e, "下载入队失败"), "error");
    }
  };

  const handleDeleteSelected = () => {
    if (selected.size === 0) return;
    const selectedIndices = new Set(
      parsed.filter((_, i) => selected.has(i)).map((item) => item.index),
    );
    removeBatchItems(selectedIndices);
    setSelected(new Set());
    setImageSelection(new Map());
    setExpanded(new Set());
    addToast(`已删除 ${selected.size} 项`, "success");
  };

  const handleClearAll = () => {
    clearBatch();
    setSelected(new Set());
    setImageSelection(new Map());
    setExpanded(new Set());
    addToast("已清空所有解析结果", "success");
  };

  const hero = (
    <>
      <div className="p-4 pb-2">
        <HeroTextarea
          placeholder="在此粘贴抖音链接、分享文案或作品 ID，每行一个&#10;支持视频、图文、合集、直播回放、精选页、用户主页"
          value={links}
          onChange={(e) => setLinks(e.target.value)}
        />
        <div className="flex flex-wrap gap-1.5 pt-1">
          <HeroChip onClick={() => setLinks("https://v.douyin.com/iRNBho6/")}>
            视频链接示例
          </HeroChip>
          <HeroChip onClick={() => setLinks("https://www.douyin.com/note/7xxxxxxxx")}>
            图文链接示例
          </HeroChip>
          <span className="px-2 py-1 text-xs text-text-disabled self-center">
            每行一个链接，支持批量
          </span>
        </div>
      </div>
      <HeroActions>
        <button
          className="press-feedback lift-hover flex items-center gap-1.5 h-9 px-3 rounded-lg glass-surface text-text-secondary hover:text-purple-500 text-xs"
          onClick={handleFileImport}
          title="从 .txt / .csv 文件导入链接"
        >
          <Upload size={15} />
          导入文件
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept=".txt,.csv"
          className="hidden"
          onChange={handleFileChange}
        />
        <span className="flex-1" />
        <Badge variant="video" />
        <ParseButton disabled={!links.trim()} loading={loading} onClick={handleParse} />
      </HeroActions>
    </>
  );

  return (
    <div className="flex flex-col h-full">
      <HeroSection
        hasResults={parsed.length > 0}
        loading={loading}
        hero={hero}
        footer={
          parsed.length > 0 ? (
            <div className="sticky bottom-0 flex items-center gap-3 px-6 h-14 border-t border-border-light glass-surface">
              <span className="text-xs text-text-secondary flex-1">
                已选择 {selected.size} 个作品
              </span>
              <Button
                variant="ghost"
                size="sm"
                className="text-warning"
                disabled={selected.size === 0}
                onClick={handleDeleteSelected}
              >
                删除选中
              </Button>
              <Button
                variant="ghost"
                size="sm"
                className="text-warning"
                disabled={failedIndices.length === 0}
                onClick={handleRetryAllFailed}
                title="重试所有解析失败的链接"
              >
                重试失败项 ({failedIndices.length})
              </Button>
              <Button
                variant="ghost"
                size="sm"
                className="text-error"
                onClick={handleClearAll}
              >
                清空结果
              </Button>
              <Button disabled={selected.size === 0} onClick={handleDownload}>
                开始下载 ({selected.size})
              </Button>
            </div>
          ) : undefined
        }
      >
        {/* Error State */}
        {error && (
          <motion.div
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            className="mx-auto w-full max-w-[42rem] px-6 mt-2"
          >
            <div className="flex items-center gap-2 p-3 bg-error/10 border border-error/20 rounded-xl text-sm text-error">
              <AlertCircle size={16} />
              <span>{error}</span>
            </div>
          </motion.div>
        )}

        {/* Results（下浮瀑布流渐入） */}
        {parsed.length > 0 && (
          <div className="flex-1 flex flex-col overflow-hidden">
            {/* 左侧留白与 SubscriptionPanel 一致（AppShell pl-16 + pl-24 = 160px），
                避开悬浮 Dock 的展开图标与感应圈，避免遮挡全选/作品复选框 */}
            <div className="flex items-center justify-between pl-24 pr-16 py-2 border-b border-border-light">
              <label className="flex items-center gap-2 text-sm text-text-secondary cursor-pointer">
                <input
                  type="checkbox"
                  className="w-4 h-4 accent-purple-500"
                  checked={selected.size === parsed.length}
                  onChange={toggleAll}
                />
                全选
              </label>
              <span className="text-xs text-text-secondary">
                已选 {selected.size} / 共 {parsed.length} 项
              </span>
            </div>
            <div className="flex-1 overflow-y-auto pl-24 pr-4 py-2">
              {parsed.map((item, i) => {
              const isImageSet = !item.error && item.type === "image_set";
              const isExpanded = expanded.has(i);
              const imgSelCount = isImageSet
                ? (imageSelection.get(i)?.length ?? item.imageUrls?.length ?? 0)
                : 0;
              const totalImgs = item.imageUrls?.length ?? 0;
              return (
                <motion.div
                  key={item.awemeId || item.url || `item-${item.index}`}
                  custom={i}
                  variants={resultItemVariants}
                  initial="hidden"
                  animate="visible"
                  className="lift-hover rounded-xl overflow-hidden mb-1 border border-transparent hover:border-purple-500/20"
                >
                  <div
                    className={`flex items-center gap-3 px-4 py-2 rounded-xl transition-colors cursor-pointer ${selected.has(i) ? "bg-bg-selected" : "hover:bg-bg-hover"} ${item.error ? "opacity-60" : ""}`}
                    onClick={() => !item.error && toggleSelect(i)}
                  >
                    <input
                      type="checkbox"
                      className="w-4 h-4 accent-purple-500 flex-shrink-0"
                      checked={selected.has(i)}
                      onChange={() => !item.error && toggleSelect(i)}
                      disabled={!!item.error}
                    />
                    {isImageSet ? (
                      <button
                        className="flex-shrink-0 text-text-secondary hover:text-text-primary p-0.5 rounded"
                        onClick={(e) => {
                          e.stopPropagation();
                          toggleExpand(i);
                        }}
                        title={isExpanded ? "收起图片列表" : "展开图片列表"}
                      >
                        {isExpanded ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
                      </button>
                    ) : (
                      <span className="w-5 flex-shrink-0" />
                    )}
                    <div className="w-12 h-12 rounded-md bg-bg-hover flex-shrink-0 flex items-center justify-center text-text-disabled text-xs overflow-hidden">
                      {item.coverUrl ? (
                        <img src={proxyImageUrl(item.coverUrl)} alt={item.title} className="w-full h-full object-cover" />
                      ) : (
                        "封面"
                      )}
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="text-sm font-medium text-text-primary truncate">
                        {item.title || (item.error ? "解析失败" : "未知作品")}
                      </div>
                      <div className="text-xs text-text-secondary mt-0.5">
                        {item.error ? (
                          <span className="text-error">{item.error}</span>
                        ) : (
                          `@${item.author || "未知作者"}`
                        )}
                      </div>
                    </div>
                    {item.error && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="flex-shrink-0 text-xs"
                        disabled={retryingItems.has(i)}
                        onClick={(e) => {
                          e.stopPropagation();
                          handleRetryItem(i);
                        }}
                      >
                        {retryingItems.has(i) ? (
                          <Loader2 size={14} className="mr-1 animate-spin" />
                        ) : null}
                        重试
                      </Button>
                    )}
                    {!item.error && (
                      <>
                        <Badge variant={item.type === "video" ? "video" : item.type === "image_set" ? "image_set" : "long_video"} />
                        <span className="text-xs text-text-secondary w-14 text-right flex-shrink-0">
                          {item.publishedAt ? formatTime(item.publishedAt) : ""}
                        </span>
                        <span className="text-xs text-text-secondary w-12 text-right flex-shrink-0">
                          {item.duration || (item.imageCount ? `${item.imageCount}张` : "")}
                        </span>
                      </>
                    )}
                  </div>
                  {/* 图文条目展开的图片选择区 */}
                  {isImageSet && isExpanded && totalImgs > 0 && (
                    <div className="px-4 py-3 pl-[4.5rem] bg-bg-gray/50">
                      <div className="text-xs text-text-secondary mb-2">
                        已勾选 {imgSelCount} / {totalImgs} 张图片
                      </div>
                      <div className="grid grid-cols-6 md:grid-cols-8 lg:grid-cols-10 gap-2 max-h-56 overflow-y-auto">
                        {(item.imageUrls || []).map((imgUrl, imgIdx) => {
                          const checked = imageSelection.get(i)?.includes(imgIdx) ?? true;
                          return (
                            <div key={imgIdx} className="relative group">
                              <input
                                type="checkbox"
                                className="absolute top-1 left-1 w-4 h-4 accent-purple-500 z-10"
                                checked={checked}
                                onChange={() => toggleImage(i, imgIdx)}
                                onClick={(e) => e.stopPropagation()}
                              />
                              <img
                                src={proxyImageUrl(imgUrl)}
                                alt={`图片 ${imgIdx + 1}`}
                                className={`w-full aspect-square object-cover rounded-md border ${checked ? "border-purple-400" : "border-border-light opacity-40"} transition-colors`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  toggleImage(i, imgIdx);
                                }}
                              />
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </motion.div>
              );
              })}
            </div>
          </div>
        )}

        {/* Loading state */}
        {parsed.length === 0 && !error && loading && (
          <div className="flex-1 flex items-start justify-center pt-16 text-text-disabled">
            <div className="text-center">
              <Loader2 size={32} className="mx-auto mb-3 animate-spin" />
              <p className="text-sm">正在解析链接...</p>
            </div>
          </div>
        )}
      </HeroSection>
    </div>
  );
}
