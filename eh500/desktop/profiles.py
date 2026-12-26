"""只在本地保存界面偏好、用户曲线以及可选的收听记录。"""
from __future__ import annotations
import json
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from music_tuning import FREQUENCIES, MUSIC_PRESETS, PEQ_PRESETS, EQ_Q, Parametric, design

FLAT = (0.,) * 10
DEFAULT_CURVES = {"平直": FLAT, **MUSIC_PRESETS, **PEQ_PRESETS}
DEFAULTS = dict(auto=True, live=True, tray=True, keys=False, media=False, history=False,
                enabled=True, volume=25, curve=FLAT, scenes=[], curves={}, page=1,
                accent="#EEE4D6", battery_alert=False, route=True, global_output=False,
                match_rate=True)
ACCENTS = {"暖白": "#EEE4D6", "月蓝": "#ADCDFB", "薄荷": "#A4DEC3", "暮粉": "#EDB7CB"}


def checked_curve(values):
    if isinstance(values,Parametric):
        return values
    if isinstance(values,dict) and set(values)=={"hz","q","db"}:
        return Parametric(values["hz"],values["q"],values["db"])
    if not (isinstance(values,(list,tuple)) and len(values)==10 and all(
            type(x) in (int,float) and -6 <= x <= 6 and math.isfinite(x) for x in values)):
        raise ValueError("需要十个 −6 到 +6 dB 的数值")
    return tuple(float(x) for x in values)


def _valid_label(name):
    return (isinstance(name,str) and 0<len(name)<=24 and name.strip()==name
            and name.isprintable() and "&" not in name)


def valid_name(name):
    return _valid_label(name) and name not in DEFAULT_CURVES


def scene_ok(s):
    return (isinstance(s,dict) and _valid_label(s.get("name")) and s.get("mode") in (1,2,3)
            and s.get("level") in (0,1,2) and s.get("eq") in (1,2,3,4)
            and isinstance(s.get("when"),str) and isinstance(s.get("exe"),str)
            and (not s["when"] or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",s["when"]))
            and (not s["exe"] or re.fullmatch(r'[^<>:"/\\|?*\r\n]{1,95}\.exe',s["exe"],re.I)))


def curve_map(items):
    if not isinstance(items,dict) or len(items)>96 or not all(map(_valid_label,items)):
        raise ValueError("预设名称或数量无效")
    return {name:checked_curve(v) for name,v in items.items()}


def _personal_curves(curves):
    # 旧偏好和导入文件中可能有与新内置项同名的曲线。只合并完全相同的版本。
    for name in tuple(curves):
        if name not in DEFAULT_CURVES:continue
        value=curves.pop(name)
        if value==DEFAULT_CURVES[name]:continue
        renamed=name+" (个人)"
        n=1
        while renamed in curves:
            n+=1
            renamed=f"{name} (个人 {n})"
        curves[renamed]=value
    return curves


def _encode(value):
    if isinstance(value,Parametric):
        return dict(hz=value.hz,q=value.q,db=value.db)
    raise TypeError(f"不能保存 {type(value).__name__}")


def save_json(path, data):
    tmp=path.with_name(path.name+".part")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False,default=_encode),encoding="utf8")
    os.replace(tmp,path)


def export_curves(curves):
    checked=curve_map(curves)
    if any(isinstance(c,Parametric) for c in checked.values()):
        return dict(format="eh500.eq.v2",hz=FREQUENCIES,curves=checked)
    return dict(format="eh500.eq.v1",hz=FREQUENCIES,curves=checked)


def load_export(path, existing):
    if path.stat().st_size>262144:
        raise ValueError("预设文件过大")
    doc=json.loads(path.read_text(encoding="utf-8-sig"))
    if not (isinstance(doc,dict) and doc.get("format") in ("eh500.eq.v1","eh500.eq.v2")
            and doc.get("hz")==list(FREQUENCIES)):
        raise ValueError("需要 EH500 Connect 十段预设文件")
    merged=existing.copy()
    imported=curve_map(doc.get("curves"))
    if doc["format"]!="eh500.eq.v2" and any(isinstance(v,Parametric) for v in imported.values()):
        raise ValueError("参数均衡预设需要 v2 格式")
    for name,v in _personal_curves(imported).items():
        candidate=name
        i=1
        while candidate in merged and merged[candidate]!=v:
            i+=1
            candidate=f"{name[:19]} ({i})"
        merged[candidate]=v
    return curve_map(merged)


def apo_text(gains, rate=48000):
    stages,pre=design(gains,rate)
    hz,q=(gains.hz,gains.q) if isinstance(gains,Parametric) else (FREQUENCIES,(EQ_Q,)*10)
    if max(hz)*2>=rate:
        raise ValueError("有频点达到当前采样率的一半，请降低频点后再导出")
    return "\n".join(["# EH500 Connect / "+str(rate)+" Hz", f"Preamp: {pre:.5f} dB"]+
        [f"Filter {i}: ON PK Fc {f} Hz Gain {v:.5f} dB Q {width:.8f}"
         for i,(f,v,width) in enumerate(zip(hz,stages,q),1)]) + "\n"


class Settings(dict):
    def __init__(self,folder):
        super().__init__(DEFAULTS)
        self.update(curves={},scenes=[])
        folder.mkdir(parents=True,exist_ok=True)
        self.path=folder/"preferences.json"
        self.warning=""
        if not self.path.exists():
            return
        try:
            saved=json.loads(self.path.read_text(encoding="utf8"))
            if not isinstance(saved,dict):
                raise ValueError
            self.update({k:v for k,v in saved.items() if type(DEFAULTS.get(k)) is bool and type(v) is bool})
            self["curve"]=checked_curve(saved["curve"])
            self["curves"]=_personal_curves(curve_map(saved["curves"]))
            self["scenes"]=[s for s in saved["scenes"] if scene_ok(s)]
            if saved["accent"] in ACCENTS.values():
                self["accent"]=saved["accent"]
            for k,high in (("volume",100),("page",5)):
                if type(saved.get(k)) is int and 0<=saved[k]<=high:
                    self[k]=saved[k]
        except (OSError,KeyError,TypeError,ValueError):
            self.warning="偏好文件异常，已保留副本。"
            self.path.replace(self.path.with_suffix(f".{time.time_ns()}.invalid"))
            self.update(DEFAULTS,curves={},scenes=[])

    def save(self):
        save_json(self.path,self)


def duration(sec):
    minutes,seconds=divmod(int(sec),60)
    hours,minutes=divmod(minutes,60)
    if hours: return f"{hours} 小时 {minutes} 分"
    return f"{minutes} 分 {seconds} 秒" if minutes else f"{seconds} 秒"


class Journal:
    """每段只记实际采样秒数。暂停、休眠和失去会话不补时。"""
    def __init__(self,folder):
        self.db=sqlite3.connect(folder/"listening.sqlite3")
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS battery(t INTEGER PRIMARY KEY, value INTEGER)")
            self.db.execute("CREATE TABLE IF NOT EXISTS play(t INTEGER, title TEXT, artist TEXT, source TEXT, seconds REAL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS play_time ON play(t)")
            for table in ("battery","play"):
                self.db.execute(f"DELETE FROM {table} WHERE t<?",(int(time.time())-180*86400,))
        self.last_battery=None
        self.last_song=None
        self.last_tick=None

    def tick(self,bat,track):
        now=int(time.time())
        delta=0 if self.last_tick is None else now-self.last_tick
        self.last_tick=now
        with self.db:
            if bat is not None and (not self.last_battery or now-self.last_battery[0]>=120
                                    or self.last_battery[1]!=bat):
                self.last_battery=(now,bat)
                self.db.execute("INSERT OR REPLACE INTO battery VALUES (?,?)",self.last_battery)
            if track and self.last_song==track and 0<delta<=10:
                self.db.execute("INSERT INTO play VALUES (?,?,?,?,?)",(now,*track,delta))
        self.last_song=track

    def report(self,days):
        start=(datetime.now()-timedelta(days=days-1)).replace(hour=0,minute=0,second=0,microsecond=0)
        def select(sql):
            return self.db.execute(sql,(int(start.timestamp()),)).fetchall()
        songs=select("SELECT title,artist,SUM(seconds) AS total FROM play WHERE t>=? GROUP BY title,artist ORDER BY total DESC")
        artists=select("SELECT artist,SUM(seconds) AS total FROM play WHERE t>=? AND artist<>'' GROUP BY artist ORDER BY total DESC LIMIT 3")
        recent=select("SELECT title,artist,max(t) FROM play WHERE t>=? GROUP BY title,artist ORDER BY max(t) DESC LIMIT 10")
        sources=select("SELECT source,SUM(seconds) FROM play WHERE t>=? GROUP BY source")
        data=select("SELECT t,value FROM battery WHERE t>=? ORDER BY t")
        total=sum(s[2] for s in songs)
        text=[f"{len(songs)} 首  ·  {duration(total)}"]
        text.extend(f"{source}   {duration(sec)}" for source,sec in sources)
        if songs:
            text.extend(("", "常听歌曲", *(f"{i}   {title}   {duration(sec)}" for i,(title,_,sec) in enumerate(songs[:5],1))))
        if artists:
            text.extend(("", "常听歌手", *(f"{artist}   {duration(sec)}" for artist,sec in artists)))
        if recent:
            text.extend(("", "最近听过", *(datetime.fromtimestamp(t).strftime("%m/%d %H:%M  ")+title for title,_,t in recent)))
        return data,"\n".join(text)
