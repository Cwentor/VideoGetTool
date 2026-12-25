/** 将后端或浏览器抛出的错误转换为准确、易懂的中文提示，避免英文报错/JSON 原文直接弹给用户 */

const DEFAULT_FALLBACK = "操作失败，请稍后重试";

const STATUS_MESSAGES: Record<number, string> = {
  400: "请求参数有误，请检查输入内容",
  401: "登录状态无效或未授权，请检查 Cookie 配置",
  403: "没有访问权限或链接已过期（403），请重新解析后再试",
  404: "请求的内容不存在或已被删除（404）",
  409: "该内容已存在或当前状态不允许重复操作",
  412: "触发平台风控验证（412），请更新 Cookie 或稍后重试",
  413: "上传或请求内容过大（413）",
  416: "文件分片范围异常（416），请重新执行下载",
  422: "请求参数格式不正确（422），请检查输入内容",
  429: "请求过于频繁（429），请稍后再试",
  461: "触发平台安全验证（461），请更新 Cookie 或稍后重试",
  500: "后端服务处理出错（500），请稍后重试",
  502: "远程服务网关异常（502），请稍后重试",
  503: "服务尚未就绪或暂时繁忙（503），请稍后重试",
  504: "网络请求超时（504），请稍后重试",
};

function hasChinese(text: string): boolean {
  return /[一-龥]/.test(text);
}

function cleanFirstLine(text: string): string {
  const first = text.split(/\r?\n/)[0].trim();
  return first.length > 120 ? `${first.slice(0, 120)}…` : first;
}

function fieldLabelZh(field: string): string {
  const map: Record<string, string> = {
    url: "链接",
    urls: "链接列表",
    max_items: "抓取数量",
    interval_minutes: "扫描间隔",
    enabled: "启用状态",
    start_date: "开始日期",
    end_date: "结束日期",
    date: "日期",
    status: "状态",
    cookie: "Cookie",
    name: "名称",
  };
  return map[field] || "输入参数";
}

function extractDetailText(raw: string): string {
  let text = raw.trim();
  const prefixMatch = text.match(/^HTTP\s+\d{3}\s*[:：]\s*(.*)$/i);
  if (prefixMatch) text = prefixMatch[1].trim();

  // 兼容 {"detail": ...} JSON 字符串或 FastAPI 参数校验数组
  if (text.startsWith("{") || text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        const detail = (parsed as { detail: unknown }).detail;
        if (typeof detail === "string") return detail.trim();
        if (Array.isArray(detail) && detail.length > 0) {
          const first = detail[0] as { msg?: string; loc?: unknown[]; type?: string };
          const field = Array.isArray(first.loc)
            ? String(first.loc[first.loc.length - 1] ?? "")
            : "";
          const label = fieldLabelZh(field);
          if (first.msg?.includes("Field required") || first.type === "missing") {
            return `缺少必填项：${label}`;
          }
          return `${label}格式不正确，请检查后重试`;
        }
      }
      return text;
    } catch {
      return text;
    }
  }
  return text;
}

export function toChineseErrorText(text: string): string {
  let raw = (text || "").trim();
  if (!raw) return DEFAULT_FALLBACK;

  // 先剥离 HTTP 状态前缀，取出 detail
  const statusPrefix = raw.match(/^HTTP\s+(\d{3})\s*[:：]?\s*/i);
  const statusCode = statusPrefix ? Number(statusPrefix[1]) : null;
  if (statusPrefix) raw = raw.slice(statusPrefix[0].length).trim();

  const detail = extractDetailText(raw);

  // 网络层连接失败（浏览器原生 fetch 抛 TypeError）
  if (
    /failed to fetch|networkerror|network request failed|load failed|fetch failed/i.test(detail)
  ) {
    return "无法连接本地后端服务，请确认程序已启动或稍后重试";
  }
  if (/aborted|aborterror/i.test(detail)) {
    return "请求已取消";
  }
  if (/all connection attempts failed/i.test(detail)) {
    return "网络连接失败，无法连接到视频服务器，请检查网络后重试";
  }
  if (/econnrefused|connection refused/i.test(detail)) {
    return "连接被拒绝（目标服务未监听端口），请确认本地后端服务已启动";
  }
  if (/timeout|timed out/i.test(detail)) {
    return "网络响应超时，请检查网络后重试";
  }

  // 业务/底层常见错误模式
  if (/service not ready/i.test(detail)) {
    return "本地服务尚未就绪，请稍等片刻再试";
  }
  if (/m3u8|hls|播放列表/i.test(detail)) {
    return "该链接返回的是 m3u8 播放列表而非直接视频文件，暂不支持直接下载";
  }
  if (/ssl|certificate/i.test(detail) && !hasChinese(detail)) {
    return "安全证书校验失败，请检查网络代理或防火墙设置";
  }
  if (/permissionerror|errno 13|access is denied/i.test(detail)) {
    return "没有文件写入权限或文件正被其他程序占用，请检查下载目录";
  }
  if (/no space left|errno 28/i.test(detail)) {
    return "磁盘空间不足，请清理磁盘后重试";
  }
  if (/filenotfounderror|errno 2/i.test(detail)) {
    return "找不到目标文件或目录，请检查下载目录是否有效";
  }
  if (/ffmpeg|dash 合并/i.test(detail) && !hasChinese(detail)) {
    return "音视频合并失败，请确认已安装 ffmpeg 并加入系统环境变量";
  }
  if (/cookie/i.test(detail) && /invalid|expired|fail|test/i.test(detail) && !hasChinese(detail)) {
    return "Cookie 无效或已过期，请重新获取并填写 Cookie";
  }

  // 已经包含中文的原因（后端 detail / 下载失败原因等）：整理成可读文本
  if (hasChinese(detail)) {
    if (/^下载中断[：:]\s*\d+\s*$/.test(detail)) {
      return "下载临时文件处理被中断，请重新执行下载";
    }
    // 如果像 "网络异常重试耗尽: ..." 这类混有英文尾部，提炼成纯中文
    if (/重试耗尽/.test(detail)) {
      return "网络连接异常，多次重试仍未成功，请检查网络后重新执行";
    }
    if (/下载被异常中断/.test(detail)) {
      return cleanFirstLine(detail);
    }
    return cleanFirstLine(detail);
  }

  // 带明确 HTTP 状态码的英文/未知 detail
  if (statusCode !== null) {
    if (STATUS_MESSAGES[statusCode]) return STATUS_MESSAGES[statusCode];
    return `请求处理失败（HTTP ${statusCode}），请稍后重试`;
  }
  const bareStatus = detail.match(/^(\d{3})\s*$/);
  if (bareStatus) {
    const code = Number(bareStatus[1]);
    return STATUS_MESSAGES[code] || `请求失败（HTTP ${code}）`;
  }
  if (/\bHTTP\s*(4\d{2}|5\d{2})\b/i.test(detail)) {
    const m = detail.match(/\bHTTP\s*(4\d{2}|5\d{2})\b/i);
    const code = m ? Number(m[1]) : 500;
    return STATUS_MESSAGES[code] || `请求失败（HTTP ${code}）`;
  }
  if (/not found/i.test(detail)) {
    return "请求的内容不存在";
  }

  // 纯英文未知异常不直接甩给用户，返回中文兜底提示
  return DEFAULT_FALLBACK;
}

export function toUserMessage(err: unknown, fallback = DEFAULT_FALLBACK): string {
  let raw = "";
  if (err instanceof Error) {
    raw = err.message || err.name || "";
  } else if (typeof err === "string") {
    raw = err;
  } else if (err && typeof err === "object") {
    const obj = err as Record<string, unknown>;
    if (typeof obj.detail === "string") raw = obj.detail;
    else if (typeof obj.message === "string") raw = obj.message;
  }
  const translated = toChineseErrorText(raw);
  if (translated === DEFAULT_FALLBACK && fallback && fallback !== DEFAULT_FALLBACK) {
    return hasChinese(fallback) ? cleanFirstLine(fallback) : fallback;
  }
  return translated;
}
