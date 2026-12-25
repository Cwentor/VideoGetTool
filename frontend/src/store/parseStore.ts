/** 解析与抓取状态管理 - Zustand Store */

import { create } from "zustand";
import * as api from "../lib/api";
import { toUserMessage } from "../lib/errorMessage";

/** 前端展示用的解析结果项 */
export interface ParsedResult {
  index: number;
  url: string;
  title: string;
  author: string;
  type: "video" | "image_set" | "long_video" | "user_home" | "mix";
  awemeId?: string;
  authorSecId?: string;
  coverUrl?: string;
  duration?: string;
  imageCount?: number;
  noWatermarkUrl?: string;
  watermarkUrl?: string;
  rawJson?: Record<string, unknown>;
  imageUrls?: string[];
  itemVideoUrls?: string[];
  itemTypes?: string[];
  publishedAt?: string;
  error?: string;
}

interface ParseStore {
  // 批量解析
  batchResults: ParsedResult[];
  batchLoading: boolean;
  batchError: string | null;
  /** 正在重试的解析项索引集合 */
  retryingItems: Set<number>;

  // 主页抓取
  profileResults: ParsedResult[];
  profileLoading: boolean;
  profileError: string | null;

  /** 批量解析链接 */
  parseUrls: (urls: string[]) => Promise<void>;
  /** 重试指定索引的解析项：原位替换结果，保持位置与顺序 */
  retryItems: (indices: number[]) => Promise<void>;
  /** 清空批量解析结果 */
  clearBatch: () => void;
  /** 移除已入队下载的批量解析项 */
  removeBatchItems: (indices: Set<number>) => void;

  /** 主页抓取 */
  fetchHome: (url: string, maxItems?: number) => Promise<void>;
  /** 清空主页抓取结果 */
  clearProfile: () => void;
  /** 移除已入队下载的主页解析项 */
  removeProfileItems: (indices: Set<number>) => void;

  /** 将勾选结果入队下载，返回实际入队的解析项 */
  downloadSelected: (
    items: ParsedResult[],
    downloadDir?: string,
    /** 图文项内图片勾选索引映射：item index → 选中的图片索引数组 */
    imageSelection?: Map<number, number[]>,
  ) => Promise<ParsedResult[]>;
}

export const useParseStore = create<ParseStore>((set) => ({
  batchResults: [],
  batchLoading: false,
  batchError: null,
  retryingItems: new Set<number>(),

  profileResults: [],
  profileLoading: false,
  profileError: null,

parseUrls: async (urls: string[]) => {
	    set({ batchLoading: true, batchError: null }); // 不再清空 batchResults（追加模式）
	    try {
	      const rawResults = await api.parseUrls(urls);
	      set((state) => {
	        const offset = state.batchResults.length;
            const results: ParsedResult[] = rawResults.map((r: api.ParseResult, i: number) => ({
              index: offset + i,
          url: urls[i] || r.url || "",
          title: r.title || "",
          author: r.author || "",
          authorSecId: r.author_sec_id,
          type: (r.type as ParsedResult["type"]) || "video",
          awemeId: r.aweme_id,
          coverUrl: r.cover_url,
          duration: r.duration,
          imageCount: r.image_count,
          noWatermarkUrl: r.no_watermark_url || undefined,
          watermarkUrl: r.watermark_url || undefined,
          rawJson: r.raw_json || undefined,
          imageUrls: r.image_urls || undefined,
          itemVideoUrls: r.item_video_urls || undefined,
          itemTypes: r.item_types || undefined,
          publishedAt: r.publish_time || undefined,
          error: r.error ? toUserMessage(r.error, "链接解析失败，请检查链接是否有效") : undefined,
        }));
	        return {
	          // 追加模式：按输入顺序排列表格，新结果追加在底部
	          batchResults: [...state.batchResults, ...results],
	          batchLoading: false,
	        };
	      });
	    } catch (e) {
	      set({
	        batchError: toUserMessage(e, "解析失败，请稍后重试"),
	        batchLoading: false,
	      });
	    }
	  },

  retryItems: async (indices: number[]) => {
    if (indices.length === 0) return;
    const retrying = new Set(indices);
    set((state) => ({ retryingItems: new Set([...state.retryingItems, ...retrying]) }));
    try {
      // 按索引收集待重试的 URL（保持与入参索引一一对应）
      const urls = indices.map((idx) => useParseStore.getState().batchResults[idx]?.url || "");
      const rawResults = await api.parseUrls(urls);
      set((state) => {
        const next = [...state.batchResults];
        indices.forEach((idx, k) => {
          if (idx < 0 || idx >= next.length) return;
          const r = rawResults[k];
          if (!r) return;
          // 原位替换，保留原 index 位置；保留图片选择所需字段
          next[idx] = {
            index: idx,
            url: urls[k] || r.url || next[idx].url || "",
            title: r.title || "",
            author: r.author || "",
            authorSecId: r.author_sec_id,
            type: (r.type as ParsedResult["type"]) || "video",
            awemeId: r.aweme_id,
            coverUrl: r.cover_url,
            duration: r.duration,
            imageCount: r.image_count,
            noWatermarkUrl: r.no_watermark_url || undefined,
            watermarkUrl: r.watermark_url || undefined,
            rawJson: r.raw_json || undefined,
            imageUrls: r.image_urls || undefined,
            itemVideoUrls: r.item_video_urls || undefined,
            itemTypes: r.item_types || undefined,
            publishedAt: r.publish_time || undefined,
            error: r.error ? toUserMessage(r.error, "链接解析失败，请检查链接是否有效") : undefined,
          };
        });
        const nextRetrying = new Set(state.retryingItems);
        retrying.forEach((i) => nextRetrying.delete(i));
        return { batchResults: next, retryingItems: nextRetrying };
      });
    } catch (e) {
      set((state) => {
        const nextRetrying = new Set(state.retryingItems);
        retrying.forEach((i) => nextRetrying.delete(i));
        return {
          batchError: toUserMessage(e, "重试解析失败，请稍后重试"),
          retryingItems: nextRetrying,
        };
      });
    }
  },

  clearBatch: () => {
    set({ batchResults: [], batchError: null });
  },

  removeBatchItems: (indices) => {
    set((state) => ({
      batchResults: state.batchResults.filter((r) => !indices.has(r.index)),
    }));
  },

fetchHome: async (url: string, maxItems = 50) => {
	    set({ profileLoading: true, profileError: null }); // 不再清空 profileResults（追加模式）
	    try {
	      const result = await api.fetchHome(url, maxItems);
	      set((state) => {
	        const offset = state.profileResults.length;
            const results: ParsedResult[] = (result.items || []).map((r: api.ParseResult, i: number) => ({
              index: offset + i,
          url: r.url || "",
          title: r.title || "",
          author: r.author || "",
          authorSecId: r.author_sec_id,
          type: (r.type as ParsedResult["type"]) || "video",
          awemeId: r.aweme_id,
          coverUrl: r.cover_url,
          duration: r.duration,
          imageCount: r.image_count,
          noWatermarkUrl: r.no_watermark_url || undefined,
          watermarkUrl: r.watermark_url || undefined,
          rawJson: r.raw_json || undefined,
          imageUrls: r.image_urls || undefined,
          itemVideoUrls: r.item_video_urls || undefined,
          itemTypes: r.item_types || undefined,
          publishedAt: r.publish_time || undefined,
        }));
	        return {
	          // 追加模式：新结果追加在底部，按抓取顺序排列
	          profileResults: [...state.profileResults, ...results],
	          profileLoading: false,
	        };
	      });
	    } catch (e) {
      set({
        profileError: toUserMessage(e, "主页抓取失败，请稍后重试"),
        profileLoading: false,
      });
    }
  },

  clearProfile: () => {
    set({ profileResults: [], profileError: null });
  },

  removeProfileItems: (indices) => {
    set((state) => ({
      profileResults: state.profileResults.filter((r) => !indices.has(r.index)),
    }));
  },

  downloadSelected: async (items: ParsedResult[], downloadDir?: string, imageSelection?: Map<number, number[]>) => {
    // 仅入队可下载项（跳过 user_home 与解析失败项），返回实际入队的解析项
    const enqueued = items.filter((item) => item.type !== "user_home" && !item.error);
    const downloadItems = enqueued
      .map((item) => {
        // 如果该 item 有图片选择信息，仅提交选中的图片；否则提交全部
        const selectedImgIndices = imageSelection?.get(item.index);
        let filteredUrls = item.imageUrls;
        let filteredVideoUrls = item.itemVideoUrls;
        let filteredTypes = item.itemTypes;
        if (selectedImgIndices && item.imageUrls && item.imageUrls.length > 0) {
          const urls = item.imageUrls;
          filteredUrls = selectedImgIndices
            .map((idx) => urls[idx])
            .filter((v): v is string => Boolean(v));
          const videoUrls = item.itemVideoUrls;
          filteredVideoUrls = videoUrls
            ? selectedImgIndices.map((idx) => videoUrls[idx]).filter((v): v is string => Boolean(v))
            : undefined;
          const itemTypes = item.itemTypes;
          filteredTypes = itemTypes
            ? selectedImgIndices.map((idx) => itemTypes[idx]).filter((v): v is string => Boolean(v))
            : undefined;
        }
        return {
          url: item.url,
          title: item.title,
          author: item.author,
          author_sec_id: item.authorSecId,
          type: item.type,
          aweme_id: item.awemeId,
          cover_url: item.coverUrl,
          image_count: item.imageCount,
          duration: item.duration,
          no_watermark_url: item.noWatermarkUrl,
          watermark_url: item.watermarkUrl,
          raw_json: item.rawJson,
          image_urls: filteredUrls,
          item_video_urls: filteredVideoUrls,
          item_types: filteredTypes,
        };
      });

    if (downloadItems.length === 0) return [];

    await api.startDownload({
      source_type: "batch",
      items: downloadItems,
      download_dir: downloadDir,
    });
    return enqueued;
  },
}));

/** 从文本中提取待解析条目：抖音链接、分享文案或裸 aweme_id */
export function extractLinks(text: string): string[] {
  const tokens: string[] = [];
  const urlPattern = /https?:\/\/[^\s，。、！？,;；)）\]}>"']+/g;
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    if (/^\d+$/.test(line)) {
      tokens.push(line);
      continue;
    }
    const matches = line.match(urlPattern);
    const douyinUrls = (matches || [])
      .map((url) => url.replace(/[.,;:!?)\]}。，；：！？】》」』"']+$/g, ""))
      .filter((url) => /(^https?:\/\/([^/]+\.)?(douyin|iesdouyin)\.com)(\/|$)/i.test(url));
    if (douyinUrls.length > 0) {
      tokens.push(...douyinUrls);
    } else if (!matches && /(抖音|douyin|复制打开)/i.test(line)) {
      // 分享文案可能缺少 http 链接，交由后端返回明确错误
      tokens.push(line);
    }
  }
  return tokens;
}
