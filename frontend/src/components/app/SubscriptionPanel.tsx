import { useEffect, useState } from "react";
import {
  Loader2,
  AlertCircle,
  RefreshCw,
  Trash2,
  Download,
  Ban,
  ChevronRight,
  ChevronDown,
} from "lucide-react";
import { Button } from "../ui/button";
import { Badge, badgeTypeLabels } from "../ui/badge";
import { proxyImageUrl } from "../../lib/api";
import { useSubscriptionStore } from "../../store/subscriptionStore";
import { HeroSection, HeroActions, ParseButton } from "./Hero";

/** ISO8601 时间戳 → 短格式展示 */
function formatTime(iso: string | null | undefined): string {
  if (!iso) return "-";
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

/** 间隔分钟 → 展示文本 */
function formatInterval(minutes: number): string {
  if (minutes >= 24 * 60) {
    return `${Math.round(minutes / (24 * 60))} 天`;
  }
  if (minutes >= 60) {
    return `${Math.round(minutes / 60)} 小时`;
  }
  return `${minutes} 分钟`;
}

export default function SubscriptionPanel() {
  const {
    subscriptions,
    loading,
    error,
    loadSubscriptions,
    addSubscription,
    updateSubscription,
    deleteSubscription,
    scanSubscription,
    newItems,
    itemsLoading,
    loadNewItems,
    acceptItem,
    skipItem,
    skipAllNew,
    scanAndCollect,
    itemFilters,
    lastScans,
    setItemFilter,
    collectFiltered,
    batchOperate,
  } = useSubscriptionStore();

  // 添加表单
  const [urlInput, setUrlInput] = useState("");
  const [intervalMinutes, setIntervalMinutes] = useState(30);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [maxItems, setMaxItems] = useState(0);
  const [selectedMap, setSelectedMap] = useState<Record<number, number[]>>({});
  const [batchBusy, setBatchBusy] = useState(false);
  const [adding, setAdding] = useState(false);

  // 扫描中 / 处理中的状态（按 id 记录）
  const [scanning, setScanning] = useState<Set<number>>(new Set());
  const [processing, setProcessing] = useState<Set<number>>(new Set());
  // 展开显示新作品的订阅
  const [expanded, setExpanded] = useState<Set<number>>(new Set());

  useEffect(() => {
    loadSubscriptions();
  }, [loadSubscriptions]);

  // 监听后台扫描发现新作品的 WebSocket 事件，自动刷新（v0.4.1）
  useEffect(() => {
    const handler = () => {
      loadSubscriptions();
      // 重新加载已展开订阅的新作品列表
      expanded.forEach((subId) => loadNewItems(subId));
    };
    window.addEventListener("vgt:subscription-update", handler);
    return () => window.removeEventListener("vgt:subscription-update", handler);
  }, [expanded, loadSubscriptions, loadNewItems]);

  const handleAdd = async () => {
    if (!urlInput.trim() || adding) return;
    setAdding(true);
    const created = await addSubscription({
      url: urlInput.trim(),
      interval_minutes: intervalMinutes,
      max_items: maxItems,
      start_date: startDate || undefined,
      end_date: endDate || undefined,
    });
    setAdding(false);
    if (created) {
      setUrlInput("");
      setStartDate("");
      setEndDate("");
      setMaxItems(0);
      // 自动展开新订阅并加载其列表
      setExpanded((prev) => new Set(prev).add(created.id));
      loadNewItems(created.id);
    }
  };

  const handleFilterChange = async (
    subId: number,
    patch: { start_date?: string | null; end_date?: string | null; max_items?: number },
  ) => {
    await updateSubscription(subId, patch);
  };

  const handleScan = async (subId: number) => {
    setScanning((prev) => new Set(prev).add(subId));
    const result = await scanSubscription(subId);
    setScanning((prev) => {
      const next = new Set(prev);
      next.delete(subId);
      return next;
    });
    if (result) {
      // 手动扫描后自动展开，方便查看「本次检查多少条 / 新增多少条」统计
      setExpanded((prev) => new Set(prev).add(subId));
    }
  };

  const handleToggle = async (subId: number, enabled: number) => {
    await updateSubscription(subId, { enabled: enabled === 1 ? 0 : 1 });
  };

  const handleDelete = async (subId: number) => {
    if (!window.confirm("确定删除该订阅及全部作品记录？")) return;
    await deleteSubscription(subId);
  };

  const toggleExpand = (subId: number) => {
    const next = new Set(expanded);
    if (next.has(subId)) {
      next.delete(subId);
    } else {
      next.add(subId);
      if (!newItems[subId]) loadNewItems(subId);
    }
    setExpanded(next);
  };

  const handleAccept = async (subId: number, itemId: number, force = false) => {
    setProcessing((prev) => new Set(prev).add(itemId));
    await acceptItem(subId, itemId, force);
    setProcessing((prev) => {
      const next = new Set(prev);
      next.delete(itemId);
      return next;
    });
  };

  const handleSkip = async (subId: number, itemId: number) => {
    setProcessing((prev) => new Set(prev).add(itemId));
    await skipItem(subId, itemId);
    setProcessing((prev) => {
      const next = new Set(prev);
      next.delete(itemId);
      return next;
    });
  };

  const handleSkipAll = async (subId: number) => {
    if (!window.confirm("确定跳过该订阅的全部新作品？")) return;
    await skipAllNew(subId);
  };

  const handleCollectFiltered = async (subId: number, status: string) => {
    const label =
      status === "all" ? "当前全部作品" : status === "accepted" ? "已入队作品" : "已跳过作品";
    if (!window.confirm(`确定将列表中筛选出的「${label}」全部重新加入下载队列吗？`)) return;
    setScanning((prev) => new Set(prev).add(subId));
    await collectFiltered(subId, status);
    setScanning((prev) => {
      const next = new Set(prev);
      next.delete(subId);
      return next;
    });
  };

  const toggleSelectItem = (subId: number, itemId: number) => {
    setSelectedMap((prev) => {
      const cur = new Set(prev[subId] || []);
      if (cur.has(itemId)) cur.delete(itemId);
      else cur.add(itemId);
      return { ...prev, [subId]: Array.from(cur) };
    });
  };

  const toggleSelectAll = (subId: number, allIds: number[]) => {
    setSelectedMap((prev) => {
      const cur = new Set(prev[subId] || []);
      const allSelected = allIds.length > 0 && allIds.every((id) => cur.has(id));
      if (allSelected) return { ...prev, [subId]: [] };
      return { ...prev, [subId]: allIds };
    });
  };

  const handleBatchOperate = async (subId: number, action: "accept" | "skip") => {
    const ids = (selectedMap[subId] || []).filter((id) => Number.isFinite(id));
    if (ids.length === 0) return;
    if (action === "accept" && !window.confirm(`确定将勾选的 ${ids.length} 个作品合并为一个任务加入下载队列吗？`)) {
      return;
    }
    setBatchBusy(true);
    try {
      await batchOperate(subId, ids, action);
      setSelectedMap((prev) => ({ ...prev, [subId]: [] }));
    } finally {
      setBatchBusy(false);
    }
  };

  const handleCollectAll = async (subId: number) => {
    setScanning((prev) => new Set(prev).add(subId));
    await scanAndCollect(subId);
    setScanning((prev) => {
      const next = new Set(prev);
      next.delete(subId);
      return next;
    });
  };

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <HeroSection
        hasResults={subscriptions.length > 0}
        loading={adding}
        hero={
          <>
            <div className="p-4 pb-2">
              <div className="flex items-center gap-2">
                <input
                  placeholder="粘贴用户主页链接，例如 https://www.douyin.com/user/xxxxx"
                  value={urlInput}
                  onChange={(e) => setUrlInput(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && handleAdd()}
                  className="flex-1 h-9 px-3 rounded-lg bg-transparent border-0 outline-none text-sm text-text-primary placeholder:text-text-disabled focus:ring-0"
                />
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1 text-xs text-text-secondary">
                <input
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  title="开始日期（可选）"
                  className="h-7 px-2 rounded glass-surface text-xs text-text-secondary outline-none"
                />
                <span className="text-text-disabled">至</span>
                <input
                  type="date"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  title="结束日期（可选）"
                  className="h-7 px-2 rounded glass-surface text-xs text-text-secondary outline-none"
                />
                <select
                  value={maxItems}
                  onChange={(e) => setMaxItems(Number(e.target.value))}
                  title="单次扫描最大检查数"
                  className="h-7 px-2 rounded glass-surface text-xs text-text-secondary outline-none cursor-pointer"
                >
                  <option value={0}>不限数量</option>
                  <option value={30}>30 条</option>
                  <option value={100}>100 条</option>
                  <option value={200}>200 条</option>
                  <option value={500}>500 条</option>
                  <option value={1000}>1000 条</option>
                </select>
                <span className="text-text-disabled">
                  每 {formatInterval(intervalMinutes)} 自动扫描；不限或设起始日期后自动多页翻页，直到日期下界或无更多数据（筛选单日可将起止日期设为同一天）
                </span>
              </div>
            </div>
            <HeroActions>
              <select
                className="h-9 px-3 rounded-lg glass-surface text-xs text-text-secondary outline-none cursor-pointer"
                value={intervalMinutes}
                onChange={(e) => setIntervalMinutes(Number(e.target.value))}
                title="扫描间隔"
              >
                {[5, 10, 15, 30, 60, 120, 180, 360, 720, 1440].map((n) => (
                  <option key={n} value={n}>
                    {formatInterval(n)}
                  </option>
                ))}
              </select>
              <span className="flex-1" />
              <ParseButton
                label="订阅"
                disabled={!urlInput.trim()}
                loading={adding}
                onClick={handleAdd}
              />
            </HeroActions>
          </>
        }
      >
        {/* 错误提示 */}
        {error && (
          <div className="mx-auto w-full max-w-[42rem] px-6 mt-2">
            <div className="flex items-center gap-2 p-3 bg-error/10 border border-error/20 rounded-xl text-sm text-error">
              <AlertCircle size={16} />
              <span>{error}</span>
            </div>
          </div>
        )}

        {/* 订阅列表 */}
        <div className="flex-1 flex flex-col overflow-hidden">
          {/* 左内边距须让卡片左缘（pl-16 + pl-24 = 160px）离开悬浮 Dock 的展开判定圈
              （距主球中心 138px），否则鼠标移向收起箭头会触发 Dock 弹出、点击被遮罩吞掉 */}
          <div className="flex-1 overflow-y-auto pl-24 pr-10 pt-2 pb-4">
        {loading && subscriptions.length === 0 ? (
          <div className="flex items-center justify-center py-16 text-text-disabled">
            <Loader2 size={32} className="mr-3 animate-spin" />
            <span className="text-sm">加载订阅中...</span>
          </div>
        ) : subscriptions.length === 0 ? (
          <div />
        ) : (
          <div className="space-y-3">
            {subscriptions.map((sub) => {
              const isExpanded = expanded.has(sub.id);
              const items = newItems[sub.id] || [];
              const itemsLoadingFlag = itemsLoading[sub.id];
              const isScanning = scanning.has(sub.id);
              const name = sub.name || sub.url;
              return (
                <div
                  key={sub.id}
                  className="border border-border-light rounded-sm bg-bg-input/50"
                >
                  {/* 订阅头部 */}
                  <div className="flex items-center gap-3 px-4 py-3">
                    <button
                      className="flex-shrink-0 text-text-secondary hover:text-text-primary p-0.5 rounded"
                      onClick={() => toggleExpand(sub.id)}
                      title={isExpanded ? "收起新作品" : "展开新作品"}
                    >
                      {isExpanded ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
                    </button>
                    <div className="flex-1 min-w-0">
                      <div className="text-sm font-medium text-text-primary truncate">
                        {name}
                        {sub.id != null && sub.new_count > 0 && (
                          <span className="ml-2 inline-flex items-center rounded-full bg-purple-500 text-white text-xs px-2 py-0.5">
                            {sub.new_count} 新
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-text-secondary mt-0.5 truncate">
                        {sub.url}
                      </div>
                      <div className="text-xs text-text-secondary mt-0.5">
                        每 {formatInterval(sub.interval_minutes)} 扫描一次 ·
                        上次扫描 {formatTime(sub.last_scan_at)}
                        {sub.last_scan_status === "error" && (
                          <span className="text-error ml-1">
                            （失败{sub.last_scan_error ? `: ${sub.last_scan_error}` : ""}）
                          </span>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-2 mt-1.5 text-xs text-text-secondary">
                        <span>日期</span>
                        <input
                          type="date"
                          value={sub.start_date || ""}
                          onChange={(e) =>
                            handleFilterChange(sub.id, { start_date: e.target.value || null })
                          }
                          title="开始日期（含当天，清空则不限起始）"
                          className="h-6 px-1.5 rounded glass-surface text-xs text-text-secondary outline-none"
                        />
                        <span>至</span>
                        <input
                          type="date"
                          value={sub.end_date || ""}
                          onChange={(e) =>
                            handleFilterChange(sub.id, { end_date: e.target.value || null })
                          }
                          title="结束日期（含当天，清空则不限结束）"
                          className="h-6 px-1.5 rounded glass-surface text-xs text-text-secondary outline-none"
                        />
                        <span className="ml-1">单次上限</span>
                        <select
                          value={sub.max_items}
                          onChange={(e) =>
                            handleFilterChange(sub.id, { max_items: Number(e.target.value) })
                          }
                          title="0 为不限，自动多页翻页"
                          className="h-6 px-1.5 rounded glass-surface text-xs text-text-secondary outline-none cursor-pointer"
                        >
                          <option value={0}>不限</option>
                          <option value={30}>30</option>
                          <option value={100}>100</option>
                          <option value={200}>200</option>
                          <option value={500}>500</option>
                          <option value={1000}>1000</option>
                        </select>
                        <span className="text-text-disabled">改后点刷新立即抓取</span>
                      </div>
                    </div>
                    <button
                      className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                        sub.enabled === 1 ? "bg-purple-500" : "bg-bg-gray"
                      }`}
                      onClick={() => handleToggle(sub.id, sub.enabled)}
                      title={sub.enabled === 1 ? "停用订阅" : "启用订阅"}
                    >
                      <span
                        className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                          sub.enabled === 1 ? "translate-x-4" : "translate-x-0.5"
                        }`}
                      />
                    </button>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={isScanning}
                      onClick={() => handleScan(sub.id)}
                      title="立即扫描"
                    >
                      {isScanning ? (
                        <Loader2 size={14} className="animate-spin" />
                      ) : (
                        <RefreshCw size={14} />
                      )}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="text-warning"
                      onClick={() => handleDelete(sub.id)}
                      title="删除订阅"
                    >
                      <Trash2 size={14} />
                    </Button>
                  </div>

                  {/* 新作品列表 */}
                  {isExpanded && (
                    <div className="border-t border-border-light px-4 py-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                        <div className="flex items-center gap-2 text-xs text-text-secondary">
                          {(() => {
                            const curIds = items.map((it) => it.id);
                            const selSet = new Set(selectedMap[sub.id] || []);
                            const selVisibleCount = curIds.filter((id) => selSet.has(id)).length;
                            const allSelected = curIds.length > 0 && selVisibleCount === curIds.length;
                            return (
                              <input
                                type="checkbox"
                                aria-label="全选当前列表"
                                title="全选 / 取消全选当前列表"
                                checked={allSelected}
                                ref={(el) => {
                                  if (el)
                                    el.indeterminate = selVisibleCount > 0 && !allSelected;
                                }}
                                onChange={() => toggleSelectAll(sub.id, curIds)}
                                className="w-3.5 h-3.5 accent-purple-600 cursor-pointer flex-shrink-0"
                              />
                            );
                          })()}
                          <select
                            aria-label="作品状态筛选"
                            value={itemFilters[sub.id] ?? "new"}
                            onChange={(e) => {
                              setSelectedMap((prev) => ({ ...prev, [sub.id]: [] }));
                              setItemFilter(sub.id, e.target.value);
                            }}
                            className="h-7 px-2 rounded-md border border-border-light bg-bg-input text-xs text-text-primary outline-none cursor-pointer"
                          >
                            <option value="new">新作品</option>
                            <option value="all">全部作品</option>
                            <option value="accepted">已入队</option>
                            <option value="skipped">已跳过</option>
                          </select>
                          <span>
                            共 {items.length} 条
                            {(() => {
                              const selSet = new Set(selectedMap[sub.id] || []);
                              const cnt = items.filter((it) => selSet.has(it.id)).length;
                              return cnt > 0 ? ` · 已选 ${cnt}` : "";
                            })()}
                            {itemsLoadingFlag && (
                              <Loader2 size={12} className="inline ml-1 animate-spin" />
                            )}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          {(() => {
                            const selSet = new Set(selectedMap[sub.id] || []);
                            const selIds = items
                              .filter((it) => selSet.has(it.id))
                              .map((it) => it.id);
                            if (selIds.length > 0) {
                              return (
                                <>
                                  <Button
                                    variant="primary"
                                    size="sm"
                                    disabled={batchBusy}
                                    onClick={() => handleBatchOperate(sub.id, "accept")}
                                  >
                                    <Download size={14} className="mr-1" />
                                    下载所选 ({selIds.length})
                                  </Button>
                                  <Button
                                    variant="ghost"
                                    size="sm"
                                    className="text-warning"
                                    disabled={batchBusy}
                                    onClick={() => handleBatchOperate(sub.id, "skip")}
                                  >
                                    跳过所选
                                  </Button>
                                  <Button
                                    variant="ghost"
                                    size="sm"
                                    disabled={batchBusy}
                                    onClick={() =>
                                      setSelectedMap((prev) => ({ ...prev, [sub.id]: [] }))
                                    }
                                  >
                                    取消选择
                                  </Button>
                                </>
                              );
                            }
                            return null;
                          })()}
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={items.length === 0 || batchBusy}
                            onClick={() => {
                              const f = itemFilters[sub.id] ?? "new";
                              if (f === "new") handleCollectAll(sub.id);
                              else handleCollectFiltered(sub.id, f);
                            }}
                            title={
                              (itemFilters[sub.id] ?? "new") === "new"
                                ? "扫描主页并将全部新作品入队下载"
                                : "将当前筛选显示的全部作品重新加入下载队列"
                            }
                          >
                            <Download size={14} className="mr-1" />
                            全部下载
                          </Button>
                          {(itemFilters[sub.id] ?? "new") === "new" && (
                            <Button
                              variant="ghost"
                              size="sm"
                              className="text-warning"
                              disabled={items.length === 0}
                              onClick={() => handleSkipAll(sub.id)}
                            >
                              <Ban size={14} className="mr-1" />
                              全部跳过
                            </Button>
                          )}
                        </div>
                      </div>

                      {lastScans[sub.id] && (
                        <div className="mb-2 text-xs text-text-secondary flex flex-wrap items-center gap-1.5">
                          <span>
                            上次扫描：检查 {lastScans[sub.id].scanned_items} 条作品，新增{" "}
                            {lastScans[sub.id].new_count} 条新作品
                          </span>
                          {lastScans[sub.id].scanned_items > lastScans[sub.id].new_count &&
                            (itemFilters[sub.id] ?? "new") === "new" && (
                              <button
                                type="button"
                                className="text-purple-500 hover:underline cursor-pointer"
                                onClick={() => setItemFilter(sub.id, "all")}
                              >
                                （其余已在列表中，点击查看全部作品）
                              </button>
                            )}
                        </div>
                      )}

                      {itemsLoadingFlag && items.length === 0 ? (
                        <div className="py-4 text-center text-text-disabled text-xs">
                          加载中...
                        </div>
                      ) : items.length === 0 ? (
                        <div className="py-4 text-center text-text-disabled text-xs">
                          {(itemFilters[sub.id] ?? "new") === "new"
                            ? "暂无未处理的新作品。已入队或已跳过的作品不在此列表，可切换上方筛选查看「全部作品」。"
                            : "当前筛选条件下暂无作品"}
                        </div>
                      ) : (
                        <div className="divide-y divide-border-light">
                          {items.map((item) => {
                            const isProcessing = processing.has(item.id);
                            const typeLabel =
                              (badgeTypeLabels as Record<string, string>)[item.type] || "未知";
                            const variant =
                              item.type === "image_set"
                                ? "image_set"
                                : item.type === "long_video"
                                  ? "long_video"
                                  : "video";
                            const isSelected = (selectedMap[sub.id] || []).includes(item.id);
                            return (
                              <div
                                key={item.id}
                                onClick={() => toggleSelectItem(sub.id, item.id)}
                                className={`flex items-center gap-3 py-2 rounded-md px-1.5 cursor-pointer transition-colors ${
                                  isSelected ? "bg-bg-selected" : "hover:bg-bg-hover"
                                }`}
                              >
                                <input
                                  type="checkbox"
                                  aria-label={`选择作品 ${item.title || item.id}`}
                                  checked={isSelected}
                                  onChange={() => toggleSelectItem(sub.id, item.id)}
                                  onClick={(e) => e.stopPropagation()}
                                  className="w-3.5 h-3.5 accent-purple-600 cursor-pointer flex-shrink-0"
                                />
                                <div className="w-12 h-12 rounded-sm bg-bg-hover flex-shrink-0 flex items-center justify-center text-text-disabled text-xs overflow-hidden">
                                  {item.cover_url ? (
                                    <img
                                      src={proxyImageUrl(item.cover_url)}
                                      alt={item.title || ""}
                                      className="w-full h-full object-cover"
                                    />
                                  ) : (
                                    "封面"
                                  )}
                                </div>
                                <div className="flex-1 min-w-0">
                                  <div className="text-sm text-text-primary truncate">
                                    {item.title || "未知作品"}
                                  </div>
                                  <div className="text-xs text-text-secondary mt-0.5 truncate">
                                    @{item.author || "未知作者"} · 发布于{" "}
                                    {formatTime(item.publish_time)}
                                  </div>
                                </div>
                                <Badge variant={variant} />
                                <span className="text-xs text-text-secondary w-12 text-right flex-shrink-0">
                                  {item.duration || (item.image_count ? `${item.image_count}张` : "")}
                                </span>
                                <span className="text-xs text-text-secondary w-16 flex-shrink-0">
                                  {typeLabel}
                                </span>
                                {item.status !== "new" && (
                                  <span
                                    className={`text-xs w-12 text-center flex-shrink-0 ${
                                      item.status === "accepted"
                                        ? "text-success"
                                        : "text-text-disabled"
                                    }`}
                                  >
                                    {item.status === "accepted" ? "已入队" : "已跳过"}
                                  </span>
                                )}
                                <Button
                                  variant={item.status === "new" ? "primary" : "ghost"}
                                  size="sm"
                                  disabled={isProcessing}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleAccept(sub.id, item.id, item.status !== "new");
                                  }}
                                  title={item.status === "new" ? "下载该作品" : "重新入队下载该作品"}
                                >
                                  {isProcessing ? (
                                    <Loader2 size={14} className="animate-spin" />
                                  ) : (
                                    <Download size={14} className="mr-1" />
                                  )}
                                  {item.status === "accepted" ? "重新下载" : "下载"}
                                </Button>
                                {item.status === "new" && (
                                  <Button
                                    variant="ghost"
                                    size="sm"
                                    className="text-warning"
                                    disabled={isProcessing}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      handleSkip(sub.id, item.id);
                                    }}
                                    title="跳过该作品"
                                  >
                                    跳过
                                  </Button>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
          </div>
        </div>
      </HeroSection>
    </div>
  );
}