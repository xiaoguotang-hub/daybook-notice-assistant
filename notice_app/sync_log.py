"""Rotating local synchronization diagnostics. No message text, raw errors or screenshots."""
import json, logging, threading, time, os
from pathlib import Path
from uuid import uuid4
from datetime import datetime

LOCK=threading.RLock()
REASONS = dict(
    qq_gap_data="QQ 回查清单格式异常，已保留原进度",
    qq_gap="QQ 有未解码记录，已单独标记待核对", qq_recheck="历史记录回查未完成，保留待核对位置",
    clock_rollback="系统时间早于同步进度", timeout="导出超时", source_unavailable="导出来源不可用",
    exporter_internal="导出器内部异常", invalid_output="无法解析导出结果", low_disk="磁盘剩余空间不足",
    visual_ready_timeout="等待微信就绪超时", visual_source_mismatch="微信来源配置不匹配",
    visual_ocr="系统文字识别失败", visual_stop_requested="已请求停止微信读取",
    ai_model_call="模型调用失败", ai_upstream="模型服务暂不可用",
    visual_bottom='无法确认最新位置，保留原进度',visual_internal='微信采集内部异常',visual_page_gap="相邻屏没有可靠重叠，保留原进度",visual_unavailable="微信主窗口未就绪或未登录",visual_search_unavailable="未确认搜索框，已阻止输入",
    visual_anchor_missing="未找到上次阅读位置",visual_title_mismatch="标题未通过白名单核对",
    visual_group_not_found="未找到唯一群聊结果",visual_unread="前序中断或预算用尽，未读取",
    visual_interrupted="用户操作或桌面状态变化，已停止",visual_empty="未识别到文字",visual_timeout="读取超时",
    unreadable_record="QQ 导出返回无法读取的记录",storage_error="本地存储失败",sync_internal="同步内部异常",
    visual_input_blocked="微信窗口未接受输入",visual_ocr_unavailable="系统 OCR 不可用",cycle_timeout="整轮超时",
    ai_auth="模型鉴权失败",ai_timeout="模型超时",ai_network="网络异常",ai_balance="模型余额不足",
    ai_rate_limit="模型限流",ai_request="模型请求参数或配置有误",
    ai_not_found="模型或接口地址不存在",ai_error="模型处理异常",
    ai_model_output="模型响应格式异常",ai_item_schema="事项结构校验失败",
    capture_recovery="上次采集记录未能恢复",retry="第二轮仅补同步失败来源",ok="完成",start="开始",partial="部分完成")


class Log:
    def __init__(self,db,mode):
        self.path=Path(db).parent/"sync-events.jsonl"
        self.mode=mode
        self.run=uuid4().hex[:12]
        self.start=time.monotonic()
        self.errors=set()
        self.second=set()
        self.trace={}
        self.emit(None,"start")

    def emit(self,source,code,**metrics):
        sid=source["id"] if source else None
        if sid and code not in ("ok","start","retry","partial","qq_gap","qq_recheck"):
            self.errors.add(sid)
        event=dict(at=datetime.now().astimezone().isoformat(timespec="seconds"),run=self.run,mode=self.mode,
                   sid=sid,attempt=2 if sid in self.second else 1,platform=source["source"] if source else "",code=code,
                   reason=REASONS.get(code,"模型处理异常" if code.startswith("ai_") else "同步异常"),
                   ms=round((time.monotonic()-self.start)*1000),**metrics)
        try:
            with LOCK:
                if self.path.exists() and self.path.stat().st_size>2000000:
                    os.replace(self.path,self.path.with_suffix(".previous"))
                with self.path.open("a+b") as f:
                    # A crash may have left an incomplete final JSON record.
                    if f.tell():
                        f.seek(-1, os.SEEK_END)
                        if f.read(1) != b"\n":
                            f.write(b"\n")
                    f.write((json.dumps(event,ensure_ascii=False)+"\n").encode("utf8"))
        except OSError:
            logging.error("sync_log_unavailable code=%s",code)


def recent(store):
    path=Path(store.path).parent/"sync-events.jsonl"
    sources={s["id"]:s["conversation_name"] for s in store.list_sources()}
    result=[]
    recovered=set()
    with LOCK:
        for file in (path,path.with_suffix(".previous")):
            if not file.exists():
                continue
            for line in reversed(file.read_text(encoding="utf8",errors="replace").splitlines()):
                try:
                    row=json.loads(line)
                    key = (row["run"],row["sid"])
                    if row["code"] == "ok" and row.get("attempt")==2:
                        recovered.add(key)
                    if row["code"] in ("start","ok","partial","retry"):
                        continue
                    row["name"]=sources.get(row["sid"],"整轮同步" if row["sid"] is None else "历史来源")
                    row["recovered"] = key in recovered and row["code"] not in ("qq_gap","qq_recheck")
                    result.append(row)
                except (ValueError,KeyError,TypeError):
                    continue
                if len(result)>=100:
                    return result
    return result
