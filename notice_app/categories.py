"""User classification is independent of scheduling and AI status."""
import re

# Expressions are also used by the manual-entry preview in the browser.
RULES = [
    ("review", "复习", r"复习|备考|刷题|温习|背单词|错题|考前准备|预习"),
    ("work", "作业与文稿", r"纪要|会议记录|会后总结|作业|文稿|实验报告|读书报告|课程设计|论文|汇报准备|汇报材料|总结报告|发言稿|策划书|写报告|整理材料|制作.*PPT|撰写|习题"),
    ("apply", "报名申请", r"面签|签证|报名|申请|填报|注册|选课|奖学金|助学金|入党材料|投递|信息表"),
    ("exam", "考试", r"考试|期末考|期中考|补考|测验|小测|笔试|口试|答辩|考核|四六级|四级|六级|考场"),
    ("meeting", "会议", r"团会|组织生活会|交流会|动员会|讨论会|答疑会|见面会|会议|开会|组会|例会|班会|大会|学代会|团代会|参会|座谈|研讨会|晨会|线上会|分享会"),
    ("job", "实习与兼职", r"实习|兼职|家教|面试|招聘|求职|简历|宣讲会|入职"),
    ("research", "科研与竞赛", r"科研|竞赛|比赛|大创|课题|创新项目|挑战杯|建模|科研训练|实验室|调研"),
    ("class", "课程与实验", r"上课|听课|课程|实验|补课|调课|课堂|实训|课设|讲座|培训|教学"),
    ("group", "班团事务", r"团支|班委|团委|党支部|团员|党团|学生会|团费|班费|支部|团日|团课|值班|学委|团建"),
    ("activity", "校园活动", r"活动|志愿|社团|晚会|运动会|演出|排练|迎新|校庆|聚餐|打卡|公益"),
    ("life", "生活", r"宿舍|寝室|快递|取件|缴费|交费|水电|体检|就医|医院|看病|健身|跑步|买票|车票|出行|购物|生日|返校|离校"),
    ("other", "其他", ""),
]
CODES = {code for code, _, _ in RULES}


def infer(task):
    for text in (task.get("title"), task.get("action")):
        if text:
            for code, _, pattern in RULES:
                if pattern and re.search(pattern, text, re.I):
                    return code
    return "other"


def decorate(store, tasks):
    with store._lock:
        prefs = dict(store.conn.execute(
            "SELECT key,value FROM app_meta WHERE key GLOB 'category:*' OR key GLOB 'starred:*'"
        ))
    for task in tasks:
        tid = task["id"]
        saved = prefs.get("category:" + tid)
        task["category_auto"] = infer(task)
        task["category_override"] = saved if saved in CODES else ""
        task["category"] = task["category_override"] or task["category_auto"]
        task["starred"] = prefs.get("starred:" + tid) == "1"


def set_preference(store, tid, payload):
    if set(payload) == {"starred"} and isinstance(payload["starred"], bool):
        key, value = "starred:" + tid, "1" if payload["starred"] else ""
    elif set(payload) == {"category"} and valid(payload["category"]):
        key, value = "category:" + tid, payload["category"]
    else:
        raise ValueError("请选择有效分类或星标状态")
    with store._lock, store.conn:
        if not store.conn.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone():
            raise ValueError("找不到对应任务")
        if value:
            store.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)", (key,value))
        else:
            store.conn.execute("DELETE FROM app_meta WHERE key=?", (key,))


def valid(code):
    return isinstance(code, str) and (code == "" or code in CODES)
