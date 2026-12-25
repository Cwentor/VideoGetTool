/** 订阅模式状态管理 - Zustand Store（v0.4.1） */

import { create } from "zustand";
import * as api from "../lib/api";
import { toUserMessage } from "../lib/errorMessage";

interface SubscriptionStore {
  // 订阅列表
  subscriptions: api.SubscriptionResponse[];
  loading: boolean;
  error: string | null;

  // 各订阅的新作品列表（subscription_id → items）
  newItems: Record<number, api.SubscriptionItemResponse[]>;
  itemsLoading: Record<number, boolean>;
  /** 各订阅列表查看状态筛选：new / all / accepted / skipped（默认 new） */
  itemFilters: Record<number, string>;
  /** 各订阅最近一次手动扫描统计 */
  lastScans: Record<number, api.ScanResultResponse>;

  /** 加载订阅列表 */
  loadSubscriptions: () => Promise<void>;
  /** 添加订阅 */
  addSubscription: (params: {
    url: string;
    name?: string;
    interval_minutes?: number;
    max_items?: number;
    start_date?: string;
    end_date?: string;
  }) => Promise<api.SubscriptionResponse | null>;
  /** 更新订阅（启用/间隔/名称/单次上限/日期范围） */
  updateSubscription: (
    subId: number,
    params: {
      name?: string;
      interval_minutes?: number;
      enabled?: number;
      max_items?: number;
      start_date?: string | null;
      end_date?: string | null;
    },
  ) => Promise<void>;
  /** 删除订阅 */
  deleteSubscription: (subId: number) => Promise<void>;
  /** 立即扫描 */
  scanSubscription: (subId: number) => Promise<api.ScanResultResponse | null>;
  /** 加载某订阅当前筛选状态下的作品列表 */
  loadNewItems: (subId: number) => Promise<void>;
  /** 切换某订阅列表的状态筛选 */
  setItemFilter: (subId: number, status: string) => Promise<void>;
  /** 按当前筛选状态批量入队（不重新扫描） */
  collectFiltered: (subId: number, status: string) => Promise<void>;
  /** 按勾选的作品 ID 批量入队或跳过 */
  batchOperate: (
    subId: number,
    itemIds: number[],
    action: "accept" | "skip",
  ) => Promise<void>;
  /** 接受（下载）单个作品；force 允许重新下载已处理项 */
  acceptItem: (subId: number, itemId: number, force?: boolean) => Promise<void>;
  /** 跳过单个新作品 */
  skipItem: (subId: number, itemId: number) => Promise<void>;
  /** 跳过某订阅全部新作品 */
  skipAllNew: (subId: number) => Promise<void>;
  /** 扫描并全部入队下载 */
  scanAndCollect: (subId: number) => Promise<{ queued: number } | null>;
  /** 清空错误 */
  clearError: () => void;
}

export const useSubscriptionStore = create<SubscriptionStore>((set, get) => ({
  subscriptions: [],
  loading: false,
  error: null,
  newItems: {},
  itemsLoading: {},
  itemFilters: {},
  lastScans: {},

  loadSubscriptions: async () => {
    set({ loading: true, error: null });
    try {
      const subs = await api.fetchSubscriptions();
      set({ subscriptions: subs, loading: false });
    } catch (e) {
      set({ error: toUserMessage(e, "加载订阅失败"), loading: false });
    }
  },

  addSubscription: async (params) => {
    set({ error: null });
    try {
      const created = await api.addSubscription(params);
      // 重新拉取列表以拿到 new_count
      await get().loadSubscriptions();
      return created;
    } catch (e) {
      set({ error: toUserMessage(e, "添加订阅失败") });
      return null;
    }
  },

  updateSubscription: async (subId, params) => {
    set({ error: null });
    try {
      await api.updateSubscription(subId, params);
      await get().loadSubscriptions();
    } catch (e) {
      set({ error: toUserMessage(e, "更新订阅失败") });
    }
  },

  deleteSubscription: async (subId) => {
    set({ error: null });
    try {
      await api.deleteSubscription(subId);
      set((state) => {
        const newItems = { ...state.newItems };
        delete newItems[subId];
        const itemsLoading = { ...state.itemsLoading };
        delete itemsLoading[subId];
        return { newItems, itemsLoading };
      });
      await get().loadSubscriptions();
    } catch (e) {
      set({ error: toUserMessage(e, "删除订阅失败") });
    }
  },

  scanSubscription: async (subId) => {
    set({ error: null });
    try {
      const result = await api.scanSubscription(subId);
      set((state) => ({
        lastScans: { ...state.lastScans, [subId]: result },
      }));
      await get().loadSubscriptions();
      await get().loadNewItems(subId);
      return result;
    } catch (e) {
      set({ error: toUserMessage(e, "扫描失败") });
      return null;
    }
  },

  loadNewItems: async (subId) => {
    set((state) => ({
      itemsLoading: { ...state.itemsLoading, [subId]: true },
    }));
    try {
      const filter = get().itemFilters[subId] ?? "new";
      const items = await api.fetchSubscriptionItems(
        subId,
        filter === "all" ? undefined : filter,
      );
      set((state) => ({
        newItems: { ...state.newItems, [subId]: items },
        itemsLoading: { ...state.itemsLoading, [subId]: false },
      }));
    } catch (e) {
      set((state) => ({
        itemsLoading: { ...state.itemsLoading, [subId]: false },
        error: toUserMessage(e, "加载新作品失败"),
      }));
    }
  },

  setItemFilter: async (subId, status) => {
    set((state) => ({
      itemFilters: { ...state.itemFilters, [subId]: status },
    }));
    await get().loadNewItems(subId);
  },

  collectFiltered: async (subId, status) => {
    set({ error: null });
    try {
      await api.collectSubscriptionItems(subId, status);
      await get().loadSubscriptions();
      await get().loadNewItems(subId);
    } catch (e) {
      set({ error: toUserMessage(e, "批量入队下载失败") });
    }
  },

  batchOperate: async (subId, itemIds, action) => {
    set({ error: null });
    try {
      await api.batchSubscriptionItems(itemIds, action);
      await get().loadSubscriptions();
      await get().loadNewItems(subId);
    } catch (e) {
      set({ error: toUserMessage(e, action === "skip" ? "批量跳过失败" : "批量下载失败") });
    }
  },

  acceptItem: async (subId, itemId, force = false) => {
    try {
      await api.acceptSubscriptionItem(itemId, force);
      await get().loadNewItems(subId);
      await get().loadSubscriptions();
    } catch (e) {
      set({ error: toUserMessage(e, "入队下载失败") });
    }
  },

  skipItem: async (subId, itemId) => {
    try {
      await api.skipSubscriptionItem(itemId);
      await get().loadNewItems(subId);
      await get().loadSubscriptions();
    } catch (e) {
      set({ error: toUserMessage(e, "跳过失败") });
    }
  },

  skipAllNew: async (subId) => {
    try {
      await api.skipAllNewItems(subId);
      await get().loadNewItems(subId);
      await get().loadSubscriptions();
    } catch (e) {
      set({ error: toUserMessage(e, "跳过失败") });
    }
  },

  scanAndCollect: async (subId) => {
    set({ error: null });
    try {
      const result = await api.scanAndCollect(subId);
      await get().loadSubscriptions();
      await get().loadNewItems(subId);
      return result;
    } catch (e) {
      set({ error: toUserMessage(e, "扫描并下载失败") });
      return null;
    }
  },

  clearError: () => set({ error: null }),
}));
