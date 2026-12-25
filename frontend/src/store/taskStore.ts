/** 任务状态管理 - Zustand Store */

import { create } from "zustand";
import type { TaskItemResponse } from "../lib/api";
import * as api from "../lib/api";
import { toUserMessage } from "../lib/errorMessage";
import { useToastStore } from "./toastStore";

/** 前端展示用的任务项 */
export interface DisplayTask {
  id: number;
  taskId: number;
  awemeId: string;
  title: string;
  author: string;
  type: "video" | "image_set" | "long_video";
  duration: string;
  imageCount: number;
  coverUrl: string;
  status: api.TaskStatus;
  progress: number;
  downloadedBytes: number;
  totalBytes: number;
  failReason?: string;
  localPath?: string;
  createdAt: string;
}

function mapTaskItem(item: TaskItemResponse): DisplayTask {
  return {
    id: item.id ?? 0,
    taskId: item.task_id,
    awemeId: item.aweme_id ?? "",
    title: item.title ?? "",
    author: item.author ?? "",
    type: (item.type as DisplayTask["type"]) || "video",
    duration: "",
    imageCount: 0,
    coverUrl: item.cover_url || "",
    status: item.status as api.TaskStatus,
    progress: item.status === "completed" ? 100 : item.progress,
    downloadedBytes: item.downloaded_bytes,
    totalBytes: item.total_bytes,
    failReason: item.fail_reason ? toUserMessage(item.fail_reason, "下载失败，请重新执行") : undefined,
    localPath: item.local_path ?? undefined,
    createdAt: "",
  };
}

interface TaskStore {
  /** 展平后的所有任务项 */
  items: DisplayTask[];
  /** 服务端任务列表 */
  tasks: api.TaskResponse[];
  /** 加载状态 */
  loading: boolean;
  /** 错误信息 */
  error: string | null;
  /** 上次校验时间 */
  lastVerifiedAt: string | null;

  /** 从 API 加载任务数据 */
  loadTasks: () => Promise<void>;
  /** 应用 WebSocket 进度更新 */
  applyProgressUpdate: (update: { task_item_id: number; progress: number; status: string; downloaded_bytes: number; total_bytes: number }) => void;
  /** 应用单项完成/失败终态事件 */
  applyTerminalEvent: (update: { task_item_id: number; status: string; failReason?: string }) => void;
  /** 暂停单项 */
  pauseItem: (itemId: number) => Promise<void>;
  /** 恢复单项 */
  resumeItem: (itemId: number) => Promise<void>;
  /** 重新执行单项 */
  retryItem: (itemId: number) => Promise<void>;
  /** 全部失败重试 */
  retryAllFailed: () => Promise<void>;
  /** 全部暂停 */
  pauseAll: () => Promise<void>;
  /** 全部恢复 */
  resumeAll: () => Promise<void>;
  /** 清空已完成 */
  clearCompleted: () => Promise<void>;
  /** 校验已完成文件是否存在 */
  verifyFiles: () => Promise<{ missing_count: number }>;
}

/** 单飞锁：避免轮询/手动刷新并发叠加发起大量串行请求 */
let loadInFlight: Promise<void> | null = null;

function notifyActionError(e: unknown, fallback: string) {
  const msg = toUserMessage(e, fallback);
  useToastStore.getState().addToast(msg, "error");
}

export const useTaskStore = create<TaskStore>((set, get) => ({
  items: [],
  tasks: [],
  loading: false,
  error: null,
  lastVerifiedAt: null,

  loadTasks: () => {
    if (loadInFlight) return loadInFlight;
    const run = (async () => {
      set({ loading: true });
      try {
        const tasks = await api.fetchTasks();
        // 并发加载各任务 items，避免 20 个任务串行请求耗时过长
        const groups = await Promise.all(
          tasks.map((task) =>
            api.fetchTaskItems(task.id).catch(() => [] as api.TaskItemResponse[]),
          ),
        );
        const freshItems: DisplayTask[] = groups.flat().map(mapTaskItem);

        set((state) => {
          const existingMap = new Map(state.items.map((i) => [i.id, i]));
          const merged: DisplayTask[] = freshItems.map((fresh) => {
            const existing = existingMap.get(fresh.id);
            if (!existing) return fresh;
            // 本地刚收到完成通知而 API 快照还没落库完成时，不回退状态
            if (existing.status === "completed" && fresh.status !== "completed") {
              return existing;
            }
            // 同为下载中且本地有更高进度时保留高进度，避免旧快照导致进度条回跳
            if (
              existing.status === "downloading" &&
              fresh.status === "downloading" &&
              existing.progress > fresh.progress
            ) {
              return {
                ...fresh,
                progress: existing.progress,
                downloadedBytes: Math.max(existing.downloadedBytes, fresh.downloadedBytes),
              };
            }
            return fresh;
          });
          return { items: merged.sort((a, b) => b.id - a.id), tasks, loading: false, error: null };
        });
      } catch (e) {
        // 保留已有列表数据，只给出中文错误提示
        set({ error: toUserMessage(e, "加载任务列表失败，请稍后重试"), loading: false });
      }
    })();
    loadInFlight = run.finally(() => {
      loadInFlight = null;
    });
    return loadInFlight;
  },

  applyProgressUpdate: (update) => {
    set((state) => ({
      items: state.items.map((item) => {
        if (item.id !== update.task_item_id) return item;
        // 已完成项不允许被迟到的 downloading 消息拉回低进度
        if (item.status === "completed" && update.status !== "completed") {
          return item;
        }
        if (update.status === "completed") {
          return {
            ...item,
            status: "completed",
            progress: 100,
            downloadedBytes: Math.max(item.downloadedBytes, update.downloaded_bytes),
            totalBytes: update.total_bytes || item.totalBytes,
          };
        }
        if (update.status === "downloading") {
          const samePhase = item.status === "downloading";
          return {
            ...item,
            status: "downloading",
            progress: samePhase ? Math.max(item.progress, update.progress) : update.progress,
            downloadedBytes: samePhase
              ? Math.max(item.downloadedBytes, update.downloaded_bytes)
              : update.downloaded_bytes,
            totalBytes: update.total_bytes || item.totalBytes,
            failReason: undefined,
          };
        }
        return {
          ...item,
          status: update.status as api.TaskStatus,
          progress: update.progress,
          downloadedBytes: update.downloaded_bytes,
          totalBytes: update.total_bytes || item.totalBytes,
        };
      }),
    }));
  },

  applyTerminalEvent: (update) => {
    set((state) => ({
      items: state.items.map((item) => {
        if (item.id !== update.task_item_id) return item;
        if (update.status === "completed") {
          return {
            ...item,
            status: "completed",
            progress: 100,
            downloadedBytes: item.totalBytes || item.downloadedBytes,
          };
        }
        if (update.status === "failed") {
          return {
            ...item,
            status: "failed",
            failReason: toUserMessage(update.failReason || "", "下载失败，请重新执行"),
          };
        }
        return item;
      }),
    }));
  },

  pauseItem: async (itemId) => {
    try {
      await api.pauseDownload(itemId);
      set((state) => ({
        items: state.items.map((item) =>
          item.id === itemId ? { ...item, status: "paused" } : item,
        ),
      }));
    } catch (e) {
      notifyActionError(e, "暂停失败，请稍后重试");
    }
  },

  resumeItem: async (itemId) => {
    try {
      await api.resumeDownload(itemId);
      set((state) => ({
        items: state.items.map((item) =>
          item.id === itemId ? { ...item, status: "downloading" } : item,
        ),
      }));
    } catch (e) {
      notifyActionError(e, "恢复下载失败，请稍后重试");
    }
  },

  retryItem: async (itemId) => {
    try {
      // 先本地立即更新状态为 pending，进度置 0
      set((state) => ({
        items: state.items.map((item) =>
          item.id === itemId
            ? { ...item, status: "pending", progress: 0, downloadedBytes: 0, totalBytes: 0, failReason: undefined }
            : item,
        ),
      }));
      await api.retryDownload(itemId);
      // 不立即 loadTasks，等待 WebSocket 推送更新或断开时的轮询刷新
    } catch (e) {
      notifyActionError(e, "重新执行失败，请稍后重试");
      await get().loadTasks();
    }
  },

  retryAllFailed: async () => {
    try {
      set((state) => ({
        items: state.items.map((item) =>
          item.status === "failed"
            ? { ...item, status: "pending", progress: 0, downloadedBytes: 0, totalBytes: 0, failReason: undefined }
            : item,
        ),
      }));
      await api.retryAllFailed();
    } catch (e) {
      notifyActionError(e, "批量重试失败，请稍后重试");
      await get().loadTasks();
    }
  },

  pauseAll: async () => {
    try {
      await api.pauseAll();
      await get().loadTasks();
    } catch (e) {
      notifyActionError(e, "全部暂停失败，请稍后重试");
    }
  },

  resumeAll: async () => {
    try {
      await api.resumeAll();
      await get().loadTasks();
    } catch (e) {
      notifyActionError(e, "全部开始失败，请稍后重试");
    }
  },

  clearCompleted: async () => {
    try {
      await api.clearCompleted();
      await get().loadTasks();
    } catch (e) {
      notifyActionError(e, "清空已完成失败，请稍后重试");
    }
  },

  verifyFiles: async () => {
    try {
      const result = await api.verifyCompletedFiles();
      set({ lastVerifiedAt: new Date().toISOString() });
      if (result.missing_count > 0) {
        await get().loadTasks();
      }
      return result;
    } catch (e) {
      notifyActionError(e, "文件校验失败，请稍后重试");
      return { missing_count: 0 };
    }
  },
}));
