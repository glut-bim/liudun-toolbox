# -*- coding: utf-8 -*-
"""六吨工具箱 · 栏杆 / 围墙生成

沿选中的路径（模型线 / 详图线 / 墙中心线，可多选）参数化生成栏杆或围墙：
    柱 + 顶/底横档 + 格栅片（竖向 / 横向百叶 / 双横档 / 玻璃 / 实心墙）+ 可选条式基础
结果：每条路径一个 DirectShape（常规模型），可整段删除，Ctrl+Z 整体撤销。
"""
import datetime
import math
import traceback

import clr  # noqa
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from pyrevit import forms, revit, script

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    CurveElement,
    CurveLoop,
    DirectShape,
    ElementId,
    GeometryCreationUtilities,
    GeometryObject,
    Line,
    LocationCurve,
    Transaction,
    Wall,
    XYZ,
)
from System.Collections.Generic import List as DotNetList

output = script.get_output()
LOG_PATH = r"C:\Users\cyl\Documents\deepseek-harness\default-workspace\_栏杆生成日志.txt"
FT_TO_MM = 304.8
MM_TO_FT = 1.0 / FT_TO_MM

STYLES = (
    ("vertical", u"竖向格栅"),
    ("louver", u"横向百叶"),
    ("doublerail", u"双横档"),
    ("glass", u"玻璃栏板"),
    ("solid", u"实心围墙"),
)
SPAN_MODES = (
    ("even", u"均分"),
    ("ends", u"首尾吸收余量"),
    ("last", u"集中最后一段"),
)


def log_line(text):
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = u"%s | %s\n" % (stamp, text)
        with open(LOG_PATH, "ab") as fh:
            fh.write(line.encode("utf-8"))
    except Exception:
        pass


def active_doc():
    try:
        doc = revit.doc
    except Exception:
        doc = None
    if doc is not None:
        return doc
    try:
        return revit.uidoc.Document
    except Exception:
        return None


def safe_name(el):
    if el is None:
        return u"(空)"
    try:
        return u"%s" % el.Name
    except Exception:
        try:
            return u"Id %s" % el.Id.IntegerValue
        except Exception:
            return u"(无名称)"


# ---------------- 路径提取 ----------------

def curve_points(curve):
    """曲线 → 二维折线点 [(x, y, z)]；闭合曲线保留首尾闭合段。"""
    pts = []
    try:
        tess = curve.Tessellate()
        for p in tess:
            pts.append((p.X, p.Y, p.Z))
    except Exception:
        pts = []
    if len(pts) < 2:
        try:
            p0 = curve.GetEndPoint(0)
            p1 = curve.GetEndPoint(1)
            pts = [(p0.X, p0.Y, p0.Z), (p1.X, p1.Y, p1.Z)]
        except Exception:
            return []
    closed = False
    try:
        closed = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4
    except Exception:
        closed = False
    clean = [pts[0]]
    for p in pts[1:]:
        q = clean[-1]
        if math.hypot(p[0] - q[0], p[1] - q[1]) > 1e-5:
            clean.append(p)
    if closed and len(clean) >= 2:
        if math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) > 1e-4:
            clean.append((clean[0][0], clean[0][1], clean[0][2]))
    return clean


def selected_paths(uidoc, doc):
    """返回 [(标签, [(x, y)], z0)]"""
    result = []
    try:
        ids = uidoc.Selection.GetElementIds()
    except Exception:
        ids = []
    for eid in ids:
        try:
            el = doc.GetElement(eid)
        except Exception:
            el = None
        if el is None:
            continue
        curve = None
        label = u""
        try:
            if isinstance(el, Wall):
                loc = el.Location
                if isinstance(loc, LocationCurve):
                    curve = loc.Curve
                label = u"墙:%s" % safe_name(el)
            elif isinstance(el, CurveElement):
                curve = el.GeometryCurve
                label = u"线:%s" % safe_name(el)
        except Exception:
            curve = None
        if curve is None:
            continue
        pts3 = curve_points(curve)
        if len(pts3) < 2:
            continue
        z0 = pts3[0][2]
        result.append((label, [(p[0], p[1]) for p in pts3], z0))
    return result


# ---------------- 几何 ----------------

def member_solid(p1, p2, width_ft, z0, height_ft):
    """沿 p1→p2 生成一根矩形截面杆件（从 z0 向上拉伸）。"""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    length = math.hypot(dx, dy)
    if length < 1e-5 or height_ft <= 1e-6:
        return None
    nx = -dy / length
    ny = dx / length
    half = width_ft / 2.0
    a = XYZ(p1[0] + nx * half, p1[1] + ny * half, z0)
    b = XYZ(p2[0] + nx * half, p2[1] + ny * half, z0)
    c = XYZ(p2[0] - nx * half, p2[1] - ny * half, z0)
    d = XYZ(p1[0] - nx * half, p1[1] - ny * half, z0)
    loop = CurveLoop()
    try:
        loop.Append(Line.CreateBound(a, b))
        loop.Append(Line.CreateBound(b, c))
        loop.Append(Line.CreateBound(c, d))
        loop.Append(Line.CreateBound(d, a))
        loops = DotNetList[CurveLoop]()
        loops.Add(loop)
        return GeometryCreationUtilities.CreateExtrusionGeometry(loops, XYZ.BasisZ, height_ft)
    except Exception:
        return None


def oriented_box(cx, cy, ux, uy, length_ft, width_ft, z0, height_ft):
    """以 (cx, cy) 为中心、沿 (ux, uy) 方向长 length_ft、垂直方向宽 width_ft 的盒子。"""
    hx = ux * length_ft / 2.0
    hy = uy * length_ft / 2.0
    return member_solid((cx - hx, cy - hy), (cx + hx, cy + hy), width_ft, z0, height_ft)


def cumulative(pts):
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]))
    return cum


def at_distance(pts, cum, d):
    """沿折线走 d 长度处的位置与切线：(x, y, ux, uy)。"""
    n = len(pts) - 1
    if n < 1:
        return (pts[0][0], pts[0][1], 1.0, 0.0)
    total = cum[-1]
    if d < 0.0:
        d = 0.0
    if d > total:
        d = total
    seg_index = n - 1
    for i in range(n):
        if d <= cum[i + 1] + 1e-9:
            seg_index = i
            break
    i = seg_index
    seg = cum[i + 1] - cum[i]
    t = 0.0 if seg <= 1e-9 else (d - cum[i]) / seg
    if t < 0.0:
        t = 0.0
    if t > 1.0:
        t = 1.0
    x = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t
    y = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t
    dx = pts[i + 1][0] - pts[i][0]
    dy = pts[i + 1][1] - pts[i][1]
    length = math.hypot(dx, dy) or 1.0
    return (x, y, dx / length, dy / length)


def pieces_in_span(pts, cum, d0, d1):
    """把 [d0, d1] 按折线顶点切成子段 [(x1, y1, x2, y2, 长度)]。"""
    out = []
    for i in range(len(pts) - 1):
        s0 = cum[i]
        s1 = cum[i + 1]
        if s1 <= d0 + 1e-7 or s0 >= d1 - 1e-7:
            continue
        a = max(d0, s0)
        b = min(d1, s1)
        if b - a < 1e-6:
            continue
        seg = s1 - s0
        if seg < 1e-9:
            continue
        t0 = (a - s0) / seg
        t1 = (b - s0) / seg
        x1 = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t0
        y1 = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t0
        x2 = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t1
        y2 = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t1
        out.append((x1, y1, x2, y2, b - a))
    return out


def span_ranges(total, spacing, mode):
    """把总长切分为若干跨 [(d0, d1)]。"""
    if total <= 1e-6:
        return []
    if total <= spacing * 1.001 or spacing <= 1e-9:
        return [(0.0, total)]
    k = int(total / spacing)
    if k < 1:
        k = 1
    if mode == "even":
        k2 = int(round(total / spacing))
        if k2 < 1:
            k2 = 1
        step = total / float(k2)
        return [(i * step, (i + 1) * step) for i in range(k2)]
    if mode == "ends":
        rem = total - k * spacing
        half = rem / 2.0
        out = []
        d = 0.0
        for i in range(k):
            length = spacing
            if i == 0:
                length += half
            if i == k - 1:
                length += half
            out.append((d, d + length))
            d += length
        return out
    # last：前 k-1 跨按标准柱距，余量集中在最后一段
    out = []
    d = 0.0
    for i in range(k):
        length = spacing if i < k - 1 else (total - d)
        out.append((d, d + length))
        d += length
    return out


# ---------------- 参数与统计 ----------------

def default_params():
    return {
        "H": 2100.0,
        "post_spacing": 3000.0,
        "post_w": 450.0,
        "thk": 240.0,
        "p_gap": 110.0,
        "p_w": 24.0,
        "p_t": 8.0,
        "bottom_gap": 100.0,
        "rail_h": 80.0,
        "style": "vertical",
        "style_label": u"竖向格栅",
        "span_mode": "even",
        "base_on": True,
        "base_w": 600.0,
        "base_h": 150.0,
    }


def count_path(pts, params):
    """预览用：不算实体，只算数量。"""
    cum = cumulative(pts)
    total = cum[-1]
    spacing = params["post_spacing"] * MM_TO_FT
    spans = span_ranges(total, spacing, params["span_mode"])
    post_w = params["post_w"] * MM_TO_FT
    p_gap = max(params["p_gap"], 1.0) * MM_TO_FT
    style = params["style"]
    n_posts = len(spans) + 1 if spans else 0
    n_pickets = 0
    n_bars = 0
    H = params["H"] * MM_TO_FT
    rail_h = params["rail_h"] * MM_TO_FT
    bottom_gap = params["bottom_gap"] * MM_TO_FT
    usable_v = H - bottom_gap - 2.0 * rail_h
    for (d0, d1) in spans:
        usable = (d1 - d0) - post_w
        if style == "vertical" and usable > 0.0:
            n_pickets += max(1, int(round(usable / p_gap)))
        elif style == "louver" and usable_v > 0.0:
            rows = max(1, int(round(usable_v / p_gap)))
            pcs = pieces_in_span(pts, cum, d0, d1)
            n_bars += rows * max(1, len(pcs))
    return {
        "length_mm": total * FT_TO_MM,
        "spans": len(spans),
        "posts": n_posts,
        "pickets": n_pickets,
        "bars": n_bars,
    }


def build_path_solids(pts, z0, params):
    """按参数生成一条路径的全部实体，返回 (solids, 柱数, 栅片数)。"""
    solids = []
    cum = cumulative(pts)
    total = cum[-1]
    if total <= 1e-5:
        return solids, 0, 0
    post_spacing = params["post_spacing"] * MM_TO_FT
    post_w = params["post_w"] * MM_TO_FT
    thk = params["thk"] * MM_TO_FT
    p_gap = max(params["p_gap"], 1.0) * MM_TO_FT
    p_w = params["p_w"] * MM_TO_FT
    p_t = params["p_t"] * MM_TO_FT
    H = params["H"] * MM_TO_FT
    rail_h = params["rail_h"] * MM_TO_FT
    bottom_gap = params["bottom_gap"] * MM_TO_FT
    style = params["style"]
    rail_w = min(thk, max(0.06, H * 0.08))
    glass_t = 12.0 * MM_TO_FT

    spans = span_ranges(total, post_spacing, params["span_mode"])
    if not spans:
        return solids, 0, 0

    n_posts = 0
    n_pickets = 0

    # 柱（跨边界：起点 + 每跨末端），重合的柱只放一个
    post_ds = [0.0]
    for (_d0, d1) in spans:
        post_ds.append(d1)
    placed = []
    for d in post_ds:
        x, y, ux, uy = at_distance(pts, cum, d)
        dup = False
        for (px, py) in placed:
            if math.hypot(px - x, py - y) < 1e-3:
                dup = True
                break
        if dup:
            continue
        placed.append((x, y))
        solid = oriented_box(x, y, ux, uy, post_w, thk, z0, H)
        if solid is not None:
            solids.append(solid)
            n_posts += 1

    # 条式基础（不计入 H）
    if params.get("base_on", True):
        base_w = max(params["base_w"] * MM_TO_FT, thk)
        base_h = max(params["base_h"], 1.0) * MM_TO_FT
        for i in range(len(pts) - 1):
            solid = member_solid(pts[i], pts[i + 1], base_w, z0 - base_h, base_h)
            if solid is not None:
                solids.append(solid)

    if style == "solid":
        # 实心围墙：每跨直接填满
        for (d0, d1) in spans:
            for (x1, y1, x2, y2, _L) in pieces_in_span(pts, cum, d0, d1):
                solid = member_solid((x1, y1), (x2, y2), thk, z0, H)
                if solid is not None:
                    solids.append(solid)
        return solids, n_posts, n_pickets

    top_z = z0 + H - rail_h
    bot_z = z0 + bottom_gap
    mid_z = z0 + bottom_gap + rail_h + max(0.0, (H - bottom_gap - 2.0 * rail_h) / 2.0 - rail_h / 2.0)
    usable_v = H - bottom_gap - 2.0 * rail_h

    for (d0, d1) in spans:
        pcs = pieces_in_span(pts, cum, d0, d1)
        if not pcs:
            continue
        # 顶栏 / 底栏 / （双横档）中栏
        for (x1, y1, x2, y2, _L) in pcs:
            s = member_solid((x1, y1), (x2, y2), rail_w, top_z, rail_h)
            if s is not None:
                solids.append(s)
            s = member_solid((x1, y1), (x2, y2), rail_w, bot_z, rail_h)
            if s is not None:
                solids.append(s)
            if style == "doublerail":
                s = member_solid((x1, y1), (x2, y2), rail_w, mid_z, rail_h)
                if s is not None:
                    solids.append(s)
            if style == "glass" and usable_v > 0.0:
                s = member_solid((x1, y1), (x2, y2), glass_t, bot_z + rail_h, usable_v)
                if s is not None:
                    solids.append(s)

        if style == "vertical" and usable_v > 0.0:
            usable_len = (d1 - d0) - post_w
            if usable_len > 1e-4:
                n = max(1, int(round(usable_len / p_gap)))
                step = usable_len / float(n)
                start = d0 + post_w / 2.0
                for j in range(n):
                    d = start + (j + 0.5) * step
                    x, y, ux, uy = at_distance(pts, cum, d)
                    s = oriented_box(x, y, ux, uy, p_w, p_t, bot_z + rail_h, usable_v)
                    if s is not None:
                        solids.append(s)
                        n_pickets += 1
        elif style == "louver" and usable_v > 0.0:
            rows = max(1, int(round(usable_v / p_gap)))
            row_h = usable_v / float(rows)
            for r in range(rows):
                z = bot_z + rail_h + (r + 0.5) * row_h - p_w / 2.0
                for (x1, y1, x2, y2, _L) in pcs:
                    s = member_solid((x1, y1), (x2, y2), p_t, z, p_w)
                    if s is not None:
                        solids.append(s)
    return solids, n_posts, n_pickets


def build_all(doc, paths, params):
    created = []
    failures = []
    total_solids = 0
    tx = Transaction(doc, u"栏杆生成")
    tx.Start()
    try:
        cat = ElementId(BuiltInCategory.OST_GenericModel)
        for (label, pts, z0) in paths:
            try:
                solids, _np, _nk = build_path_solids(pts, z0, params)
                if not solids:
                    failures.append((label, u"没有生成任何构件"))
                    continue
                shape_list = DotNetList[GeometryObject]()
                for s in solids:
                    shape_list.Add(s)
                ds = DirectShape.CreateElement(doc, cat)
                try:
                    ds.ApplicationId = u"liudun-toolbox"
                    ds.ApplicationDataId = u"railing"
                except Exception:
                    pass
                ds.SetShape(shape_list)
                try:
                    ds.SetName(u"栏杆-%s" % params.get("style_label", u"栏杆"))
                except Exception:
                    pass
                try:
                    mark = ds.get_Parameter(BuiltInParameter.ALL_MODEL_MARK)
                    if mark is not None and not mark.IsReadOnly:
                        mark.Set(u"栏杆-%s" % params.get("style_label", u"栏杆"))
                except Exception:
                    pass
                created.append(ds.Id)
                total_solids += len(solids)
            except Exception as ex:
                failures.append((label, u"%s" % ex))
        tx.Commit()
    except Exception:
        tx.RollBack()
        raise
    return created, failures, total_solids


def describe_paths(paths, params):
    lines = []
    tot_len = 0.0
    tot_spans = 0
    tot_posts = 0
    tot_pickets = 0
    for (label, pts, _z0) in paths:
        info = count_path(pts, params)
        tot_len += info["length_mm"]
        tot_spans += info["spans"]
        tot_posts += info["posts"]
        if params["style"] == "louver":
            cnt = info["bars"]
            unit = u"横条"
        else:
            cnt = info["pickets"]
            unit = u"栅片"
        tot_pickets += cnt
        lines.append(u"%s   长 %.0f mm · %d 跨 · %d 柱 · %d %s" % (
            label, info["length_mm"], info["spans"], info["posts"], cnt, unit))
    head = u"路径 %d 条，总长 %.0f mm；合计 %d 跨 · %d 柱 · %d 根（栅片/横条）。" % (
        len(paths), tot_len, tot_spans, tot_posts, tot_pickets)
    return u"\n".join([head] + lines), tot_pickets


# ---------------- UI ----------------

SHELL_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="栏杆 / 围墙生成" Height="640" Width="600" MinWidth="560" MinHeight="580"
        WindowStartupLocation="CenterScreen" ResizeMode="CanResize"
        Background="#FFF7FBF9">
  <Grid Margin="14">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <TextBlock Grid.Row="0" TextWrapping="Wrap" Foreground="#FF66707F" Margin="0,0,0,8"
               Text="① 先在模型里选中路径（模型线 / 详图线 / 墙体中心线），可多选；再点「预览」或「生成」。生成的是单个常规模型实体，可整段删除，Ctrl+Z 整体撤销。"/>

    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="样式" VerticalAlignment="Center" Width="120" Foreground="#FF263043"/>
      <ComboBox x:Name="styleBox" Width="220" Height="28" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="2" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="总高 H (mm)" VerticalAlignment="Center" Width="86" Foreground="#FF263043"/>
      <TextBox x:Name="hBox" Width="80" Height="26" Text="2100" VerticalContentAlignment="Center"/>
      <TextBlock Text="标准柱中心距 (mm)" VerticalAlignment="Center" Width="130" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="spacingBox" Width="80" Height="26" Text="3000" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="3" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="柱宽 (mm)" VerticalAlignment="Center" Width="86" Foreground="#FF263043"/>
      <TextBox x:Name="postwBox" Width="80" Height="26" Text="450" VerticalContentAlignment="Center"/>
      <TextBlock Text="墙厚 / 厚度 (mm)" VerticalAlignment="Center" Width="130" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="thkBox" Width="80" Height="26" Text="240" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="4" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="栅片中心距 (mm)" VerticalAlignment="Center" Width="86" Foreground="#FF263043"/>
      <TextBox x:Name="gapBox" Width="80" Height="26" Text="110" VerticalContentAlignment="Center"/>
      <TextBlock Text="栅片正面宽 (mm)" VerticalAlignment="Center" Width="130" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="pwBox" Width="80" Height="26" Text="24" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="5" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="栅片厚度 (mm)" VerticalAlignment="Center" Width="86" Foreground="#FF263043"/>
      <TextBox x:Name="ptBox" Width="80" Height="26" Text="8" VerticalContentAlignment="Center"/>
      <TextBlock Text="底栏离地 (mm)" VerticalAlignment="Center" Width="130" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="bottomBox" Width="80" Height="26" Text="100" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="6" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="横档高 (mm)" VerticalAlignment="Center" Width="86" Foreground="#FF263043"/>
      <TextBox x:Name="railBox" Width="80" Height="26" Text="80" VerticalContentAlignment="Center"/>
      <TextBlock Text="跨数调整" VerticalAlignment="Center" Width="130" Margin="14,0,0,0" Foreground="#FF263043"/>
      <ComboBox x:Name="spanBox" Width="120" Height="28" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="7" Orientation="Horizontal" Margin="0,0,0,6">
      <CheckBox x:Name="baseBox" Content="生成条式基础（不计入 H）" IsChecked="True" VerticalAlignment="Center"/>
      <TextBlock Text="基础宽 (mm)" VerticalAlignment="Center" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="basewBox" Width="64" Height="26" Text="600" VerticalContentAlignment="Center"/>
      <TextBlock Text="基础高 (mm)" VerticalAlignment="Center" Margin="10,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="basehBox" Width="64" Height="26" Text="150" VerticalContentAlignment="Center"/>
    </StackPanel>

    <TextBox x:Name="infoBox" Grid.Row="8" IsReadOnly="True" TextWrapping="Wrap"
             VerticalScrollBarVisibility="Auto" Background="#FFFFFFFF"
             Foreground="#FF263043" BorderBrush="#FFBFC8D6" Margin="0,4,0,0"/>

    <StackPanel Grid.Row="9" Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,10,0,0">
      <Button x:Name="btnPreview" Content="预览" Width="88" Height="32" Margin="0,0,8,0"/>
      <Button x:Name="btnGo" Content="生成" Width="100" Height="32" FontWeight="Bold" Margin="0,0,8,0"/>
      <Button x:Name="btnClose" Content="关闭" Width="88" Height="32"/>
    </StackPanel>
  </Grid>
</Window>
"""


class RailingWindow(forms.WPFWindow):
    def __init__(self, doc, uidoc):
        forms.WPFWindow.__init__(self, SHELL_XAML, literal_string=True)
        self.doc = doc
        self.uidoc = uidoc
        self.style_box = self.FindName("styleBox")
        self.span_box = self.FindName("spanBox")
        self.info_box = self.FindName("infoBox")
        for _key, label in STYLES:
            self.style_box.Items.Add(label)
        self.style_box.SelectedIndex = 0
        for _key, label in SPAN_MODES:
            self.span_box.Items.Add(label)
        self.span_box.SelectedIndex = 0
        self.FindName("btnPreview").Click += self._on_preview
        self.FindName("btnGo").Click += self._on_go
        self.FindName("btnClose").Click += self._on_close

    def _num(self, name, default):
        box = self.FindName(name)
        try:
            text = u"%s" % box.Text
            return float(text.strip())
        except Exception:
            return default

    def _params(self):
        style_index = self.style_box.SelectedIndex
        if style_index < 0 or style_index >= len(STYLES):
            style_index = 0
        span_index = self.span_box.SelectedIndex
        if span_index < 0 or span_index >= len(SPAN_MODES):
            span_index = 0
        base_box = self.FindName("baseBox")
        try:
            base_on = bool(base_box.IsChecked)
        except Exception:
            base_on = True
        p = default_params()
        p["H"] = self._num("hBox", p["H"])
        p["post_spacing"] = self._num("spacingBox", p["post_spacing"])
        p["post_w"] = self._num("postwBox", p["post_w"])
        p["thk"] = self._num("thkBox", p["thk"])
        p["p_gap"] = self._num("gapBox", p["p_gap"])
        p["p_w"] = self._num("pwBox", p["p_w"])
        p["p_t"] = self._num("ptBox", p["p_t"])
        p["bottom_gap"] = self._num("bottomBox", p["bottom_gap"])
        p["rail_h"] = self._num("railBox", p["rail_h"])
        p["base_w"] = self._num("basewBox", p["base_w"])
        p["base_h"] = self._num("basehBox", p["base_h"])
        p["style"] = STYLES[style_index][0]
        p["style_label"] = STYLES[style_index][1]
        p["span_mode"] = SPAN_MODES[span_index][0]
        p["base_on"] = base_on
        return p

    def _check(self, params):
        if params["H"] <= 0 or params["post_spacing"] <= 0:
            return u"总高 H 与标准柱中心距必须大于 0。"
        if params["post_w"] <= 0 or params["thk"] <= 0:
            return u"柱宽与墙厚必须大于 0。"
        if params["p_gap"] <= 0:
            return u"栅片中心距必须大于 0。"
        if params["p_w"] <= 0 or params["p_t"] <= 0:
            return u"栅片正面宽与厚度必须大于 0。"
        if params["rail_h"] <= 0:
            return u"横档高必须大于 0。"
        if params["bottom_gap"] + 2.0 * params["rail_h"] >= params["H"] and params["style"] != "solid":
            return u"底栏离地 + 2×横档高 ≥ 总高 H，栅片没有高度；请调小底栏离地或横档高。"
        return None

    def _on_preview(self, sender, args):
        try:
            paths = selected_paths(self.uidoc, self.doc)
            if not paths:
                self.info_box.Text = u"没有选中可用的路径。\n请先在模型里选中模型线 / 详图线 / 墙体中心线，再点「预览」。"
                return
            params = self._params()
            err = self._check(params)
            if err:
                self.info_box.Text = err
                return
            text, _n = describe_paths(paths, params)
            self.info_box.Text = text
        except Exception:
            self.info_box.Text = u"预览出错：\n%s" % traceback.format_exc().splitlines()[-1]

    def _on_go(self, sender, args):
        try:
            paths = selected_paths(self.uidoc, self.doc)
            if not paths:
                forms.alert(u"请先在模型里选中路径（模型线 / 详图线 / 墙体中心线）。", title=u"栏杆生成")
                return
            params = self._params()
            err = self._check(params)
            if err:
                forms.alert(err, title=u"栏杆生成", warn_icon=True)
                return
            text, _n = describe_paths(paths, params)
            created, failures, total_solids = build_all(self.doc, paths, params)
            log_line(u"style=%s paths=%d created=%d solids=%d fail=%d" % (
                params["style"], len(paths), len(created), total_solids, len(failures)))
            lines = [u"生成完成：%d 条路径成功，%d 个实体（DirectShape），失败 %d 条。" % (
                len(created), total_solids, len(failures)), text]
            if failures:
                lines.append(u"失败明细：")
                for (label, msg) in failures[:8]:
                    lines.append(u"  %s：%s" % (label, msg))
            lines.append(u"生成结果为常规模型（DirectShape），可整段删除，Ctrl+Z 整体撤销。")
            result_text = u"\n".join(lines)
            self.info_box.Text = result_text
            forms.alert(result_text, title=u"栏杆生成")
        except Exception:
            tb = traceback.format_exc()
            log_line(u"EXC " + tb)
            forms.alert(u"栏杆生成出错：\n%s" % tb.splitlines()[-1], title=u"栏杆生成", warn_icon=True)

    def _on_close(self, sender, args):
        try:
            self.Close()
        except Exception:
            pass


def main():
    doc = active_doc()
    if doc is None:
        forms.alert(u"请先打开一个项目。", title=u"栏杆生成")
        return
    uidoc = revit.uidoc
    window = RailingWindow(doc, uidoc)
    window.ShowDialog()


try:
    main()
except Exception:
    tb = traceback.format_exc()
    log_line(u"FATAL " + tb)
    try:
        output.print_md(u"栏杆生成出错：\n\n```\n%s\n```" % tb)
    except Exception:
        pass
    try:
        forms.alert(u"栏杆生成出错：\n%s" % tb.splitlines()[-1], title=u"栏杆生成", warn_icon=True)
    except Exception:
        pass
