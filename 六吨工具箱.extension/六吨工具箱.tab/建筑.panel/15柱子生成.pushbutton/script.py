# -*- coding: utf-8 -*-
"""六吨工具箱 · 柱子生成（装饰柱 / 柱头柱基）

两种用法：
  1) 选中已有的柱（建筑柱 / 结构柱）→ 按选中柱的实际尺寸在原位生成装饰柱（可同时删除原柱）；
  2) 选中模型线 / 详图线 / 墙中心线 → 沿线按间距（0=只在端点和顶点）布柱。

样式：回纹方柱 / 素面方柱 / 双线方柱 / 罗马圆柱。
结果：每根柱一个 DirectShape（常规模型），可单独删除，Ctrl+Z 整体撤销。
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
    FamilyInstance,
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
LOG_PATH = r"C:\Users\cyl\Documents\deepseek-harness\default-workspace\_柱子生成日志.txt"
FT_TO_MM = 304.8
MM_TO_FT = 1.0 / FT_TO_MM

STYLES = (
    ("huiwen", u"回纹方柱"),
    ("plain", u"素面方柱"),
    ("double", u"双线方柱"),
    ("roman", u"罗马圆柱"),
)
COL_CATS = (int(BuiltInCategory.OST_Columns), int(BuiltInCategory.OST_StructuralColumns))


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
    clean = [pts[0]]
    for p in pts[1:]:
        q = clean[-1]
        if math.hypot(p[0] - q[0], p[1] - q[1]) > 1e-5:
            clean.append(p)
    return clean


def selected_paths(uidoc, doc):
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


# ---------------- 选中柱提取 ----------------

def selected_columns(uidoc, doc):
    """返回 [(标签, cx, cy, ux, uy, W, D, H, z0, element)]"""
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
        ok = False
        try:
            if isinstance(el, FamilyInstance):
                cat_id = el.Category.Id.IntegerValue if el.Category is not None else -1
                ok = cat_id in COL_CATS
        except Exception:
            ok = False
        if not ok:
            continue
        try:
            bb = el.get_BoundingBox(None)
            if bb is None:
                continue
            mn = bb.Min
            mx = bb.Max
            W = mx.X - mn.X
            D = mx.Y - mn.Y
            H = mx.Z - mn.Z
            cx = (mn.X + mx.X) / 2.0
            cy = (mn.Y + mx.Y) / 2.0
            z0 = mn.Z
            if W <= 1e-4 or H <= 1e-4:
                continue
            if D <= 1e-4:
                D = W
            ux, uy = 1.0, 0.0
            try:
                tr = el.GetTransform()
                bx = tr.BasisX
                L = math.hypot(bx.X, bx.Y)
                if L > 1e-6:
                    ux, uy = bx.X / L, bx.Y / L
            except Exception:
                pass
            result.append((safe_name(el), cx, cy, ux, uy, W, D, H, z0, el))
        except Exception:
            continue
    return result


# ---------------- 几何 ----------------

def member_solid(p1, p2, width_ft, z0, height_ft):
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
    hx = ux * length_ft / 2.0
    hy = uy * length_ft / 2.0
    return member_solid((cx - hx, cy - hy), (cx + hx, cy + hy), width_ft, z0, height_ft)


def ngon_solid(cx, cy, ux, uy, rad_x, rad_y, sides, z0, height_ft):
    """沿 (ux,uy) 方向椭圆拉伸出的 n 边棱柱（近似圆柱）。"""
    if sides < 6:
        sides = 6
    if height_ft <= 1e-6:
        return None
    vx, vy = -uy, ux
    loop = CurveLoop()
    pts = []
    for i in range(sides):
        a = 2.0 * math.pi * i / float(sides)
        lx = math.cos(a) * rad_x
        ly = math.sin(a) * rad_y
        pts.append(XYZ(cx + ux * lx + vx * ly, cy + uy * lx + vy * ly, z0))
    try:
        for i in range(sides):
            loop.Append(Line.CreateBound(pts[i], pts[(i + 1) % sides]))
        loops = DotNetList[CurveLoop]()
        loops.Add(loop)
        return GeometryCreationUtilities.CreateExtrusionGeometry(loops, XYZ.BasisZ, height_ft)
    except Exception:
        return None


def cumulative(pts):
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]))
    return cum


def at_distance(pts, cum, d):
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


def positions_along(pts, spacing_ft):
    """沿线布柱位置：间距 > 0 时按间距均分到底（最后一段余量留在末尾），否则只取顶点。"""
    cum = cumulative(pts)
    total = cum[-1]
    if spacing_ft <= 1e-6 or total <= spacing_ft * 1.001:
        out = []
        for i in range(len(pts)):
            out.append((pts[i][0], pts[i][1], 0.0))
        return out
    out = []
    d = 0.0
    while d < total - 1e-6:
        x, y, ux, uy = at_distance(pts, cum, d)
        out.append((x, y, 0.0, ux, uy))
        d += spacing_ft
    x, y, ux, uy = at_distance(pts, cum, total)
    out.append((x, y, 0.0, ux, uy))
    return out


# ---------------- 参数 ----------------

def default_params():
    return {
        "style": "huiwen",
        "style_label": u"回纹方柱",
        "W": 710.0,
        "D": 710.0,
        "H": 4000.0,
        "base_h": 505.0,
        "base_w": 930.0,
        "cap_h": 535.0,
        "cap_w": 930.0,
        "band_t": 70.0,
        "band_out": 25.0,
        "use_sel": True,
        "del_old": False,
        "spacing": 0.0,
    }


def column_solids(cx, cy, ux, uy, W_ft, D_ft, H_ft, z0, params):
    """生成一根装饰柱的实体列表。"""
    solids = []
    style = params["style"]
    base_h = min(params["base_h"] * MM_TO_FT, H_ft * 0.45)
    cap_h = min(params["cap_h"] * MM_TO_FT, H_ft * 0.45)
    if base_h + cap_h > H_ft:
        scale = H_ft * 0.9 / (base_h + cap_h)
        base_h *= scale
        cap_h *= scale
    body_h = H_ft - base_h - cap_h
    if body_h <= 1e-4:
        return solids
    base_w = max(params["base_w"] * MM_TO_FT, W_ft)
    cap_w = max(params["cap_w"] * MM_TO_FT, W_ft)
    band_t = max(params["band_t"], 1.0) * MM_TO_FT
    band_out = max(params["band_out"], 0.0) * MM_TO_FT
    band_t = min(band_t, max(body_h * 0.2, 1e-4))

    # 柱础：两级（下宽、上略收）
    s = oriented_box(cx, cy, ux, uy, base_w, base_w, z0, base_h * 0.6)
    if s is not None:
        solids.append(s)
    s = oriented_box(cx, cy, ux, uy, (base_w + W_ft) / 2.0, (base_w + D_ft) / 2.0, z0 + base_h * 0.6, base_h * 0.4)
    if s is not None:
        solids.append(s)

    # 柱身
    body_z = z0 + base_h
    if style == "roman":
        s = ngon_solid(cx, cy, ux, uy, W_ft / 2.0, D_ft / 2.0, 16, body_z, body_h)
        if s is not None:
            solids.append(s)
    else:
        s = oriented_box(cx, cy, ux, uy, W_ft, D_ft, body_z, body_h)
        if s is not None:
            solids.append(s)

    # 装饰：回纹/双线 —— 横向装饰带 + 竖向线条
    if style == "huiwen":
        n_bands = 3
        for i in range(1, n_bands + 1):
            z = body_z + body_h * i / float(n_bands + 1) - band_t / 2.0
            if style == "roman":
                s = ngon_solid(cx, cy, ux, uy, W_ft / 2.0 + band_out, D_ft / 2.0 + band_out, 16, z, band_t)
            else:
                s = oriented_box(cx, cy, ux, uy, W_ft + 2.0 * band_out, D_ft + 2.0 * band_out, z, band_t)
            if s is not None:
                solids.append(s)
        # 四角竖线
        vw = max(band_out * 2.0, 30.0 * MM_TO_FT)
        vx, vy = -uy, ux
        for sx in (-1.0, 1.0):
            for sy in (-1.0, 1.0):
                ox = ux * sx * (W_ft / 2.0) + vx * sy * (D_ft / 2.0)
                oy = uy * sx * (W_ft / 2.0) + vy * sy * (D_ft / 2.0)
                s = oriented_box(cx + ox, cy + oy, ux, uy, vw, vw, body_z + band_t * 0.5, body_h - band_t)
                if s is not None:
                    solids.append(s)
    elif style == "double":
        vw = 40.0 * MM_TO_FT
        vo = band_out
        vx, vy = -uy, ux
        # 每面两条竖线
        for side in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
            for off in (-0.22, 0.22):
                ox = ux * off * W_ft * side[0] + vx * off * D_ft * side[1]
                oy = uy * off * W_ft * side[0] + vy * off * D_ft * side[1]
                if side[0] != 0.0:
                    cx2 = cx + ux * side[0] * (W_ft / 2.0 + vo) + vx * off * D_ft
                    cy2 = cy + uy * side[0] * (W_ft / 2.0 + vo) + vy * off * D_ft
                else:
                    cx2 = cx + vx * side[1] * (D_ft / 2.0 + vo) + ux * off * W_ft
                    cy2 = cy + vy * side[1] * (D_ft / 2.0 + vo) + uy * off * W_ft
                if side[0] != 0.0:
                    s = oriented_box(cx2, cy2, ux, uy, vw, vo * 2.0, body_z, body_h)
                else:
                    s = oriented_box(cx2, cy2, ux, uy, vo * 2.0, vw, body_z, body_h)
                if s is not None:
                    solids.append(s)

    # 柱帽：两级（下收、上宽）
    cap_z = z0 + H_ft - cap_h
    s = oriented_box(cx, cy, ux, uy, (cap_w + W_ft) / 2.0, (cap_w + D_ft) / 2.0, cap_z, cap_h * 0.4)
    if s is not None:
        solids.append(s)
    s = oriented_box(cx, cy, ux, uy, cap_w, cap_w, cap_z + cap_h * 0.4, cap_h * 0.6)
    if s is not None:
        solids.append(s)
    return solids


def make_ds(doc, solids, name):
    cat = ElementId(BuiltInCategory.OST_GenericModel)
    shape_list = DotNetList[GeometryObject]()
    for s in solids:
        shape_list.Add(s)
    ds = DirectShape.CreateElement(doc, cat)
    try:
        ds.ApplicationId = u"liudun-toolbox"
        ds.ApplicationDataId = u"column"
    except Exception:
        pass
    ds.SetShape(shape_list)
    try:
        ds.SetName(name)
    except Exception:
        pass
    try:
        mark = ds.get_Parameter(BuiltInParameter.ALL_MODEL_MARK)
        if mark is not None and not mark.IsReadOnly:
            mark.Set(name)
    except Exception:
        pass
    return ds


def build_all(doc, column_jobs, path_jobs, params):
    """column_jobs: [(label, cx, cy, ux, uy, W, D, H, z0, el)]
    path_jobs: [(label, pts, z0)]"""
    created = []
    failures = []
    deleted = 0
    tx = Transaction(doc, u"柱子生成")
    tx.Start()
    try:
        # 1) 选中柱原位生成
        for (label, cx, cy, ux, uy, W, D, H, z0, el) in column_jobs:
            try:
                W_ft = W if params["use_sel"] else params["W"] * MM_TO_FT
                D_ft = D if params["use_sel"] else params["D"] * MM_TO_FT
                H_ft = H if params["use_sel"] else params["H"] * MM_TO_FT
                solids = column_solids(cx, cy, ux, uy, W_ft, D_ft, H_ft, z0, params)
                if not solids:
                    failures.append((label, u"没有生成任何实体"))
                    continue
                ds = make_ds(doc, solids, u"柱-%s" % params["style_label"])
                created.append(ds.Id)
                if params.get("del_old"):
                    try:
                        doc.Delete(el.Id)
                        deleted += 1
                    except Exception as ex:
                        failures.append((label, u"删除原柱失败：%s" % ex))
            except Exception as ex:
                failures.append((label, u"%s" % ex))

        # 2) 沿线布柱
        spacing_ft = max(params.get("spacing", 0.0), 0.0) * MM_TO_FT
        W_ft = params["W"] * MM_TO_FT
        D_ft = params["D"] * MM_TO_FT
        H_ft = params["H"] * MM_TO_FT
        for (label, pts, z0) in path_jobs:
            try:
                pos = positions_along(pts, spacing_ft)
                n = 0
                for item in pos:
                    if len(item) >= 5:
                        x, y, _z, ux, uy = item[0], item[1], item[2], item[3], item[4]
                    else:
                        x, y, _z = item[0], item[1], item[2]
                        ux, uy = 1.0, 0.0
                    solids = column_solids(x, y, ux, uy, W_ft, D_ft, H_ft, z0, params)
                    if not solids:
                        continue
                    ds = make_ds(doc, solids, u"柱-%s" % params["style_label"])
                    created.append(ds.Id)
                    n += 1
                if n == 0:
                    failures.append((label, u"没有生成柱子"))
            except Exception as ex:
                failures.append((label, u"%s" % ex))
        tx.Commit()
    except Exception:
        tx.RollBack()
        raise
    return created, failures, deleted


# ---------------- UI ----------------

SHELL_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="柱子生成（装饰柱）" Height="620" Width="580" MinWidth="540" MinHeight="580"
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
               Text="① 选已有柱（建筑柱/结构柱）→ 原位生成装饰柱；或 ② 选模型线/详图线/墙中心线 → 沿线布柱。生成的是常规模型实体，Ctrl+Z 整体撤销。"/>

    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="样式" VerticalAlignment="Center" Width="120" Foreground="#FF263043"/>
      <ComboBox x:Name="styleBox" Width="200" Height="28" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="2" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="柱身宽 W (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="wBox" Width="76" Height="26" Text="710" VerticalContentAlignment="Center"/>
      <TextBlock Text="柱身深 D (mm)" VerticalAlignment="Center" Width="110" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="dBox" Width="76" Height="26" Text="710" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="3" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="柱总高 H (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="hBox" Width="76" Height="26" Text="4000" VerticalContentAlignment="Center"/>
      <TextBlock Text="沿线布柱间距 (mm)" VerticalAlignment="Center" Width="150" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="spacingBox" Width="76" Height="26" Text="0" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="4" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="柱础高 (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="basehBox" Width="76" Height="26" Text="505" VerticalContentAlignment="Center"/>
      <TextBlock Text="柱础宽 (mm)" VerticalAlignment="Center" Width="110" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="basewBox" Width="76" Height="26" Text="930" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="5" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="柱帽高 (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="caphBox" Width="76" Height="26" Text="535" VerticalContentAlignment="Center"/>
      <TextBlock Text="柱帽宽 (mm)" VerticalAlignment="Center" Width="110" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="capwBox" Width="76" Height="26" Text="930" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="6" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="装饰带宽 (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="bandtBox" Width="76" Height="26" Text="70" VerticalContentAlignment="Center"/>
      <TextBlock Text="凸出 (mm)" VerticalAlignment="Center" Width="110" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="bandoBox" Width="76" Height="26" Text="25" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="7" Orientation="Horizontal" Margin="0,0,0,6">
      <CheckBox x:Name="useSelBox" Content="按选中柱实际尺寸" IsChecked="True" VerticalAlignment="Center"/>
      <CheckBox x:Name="delOldBox" Content="替换后删除原柱" IsChecked="False" Margin="14,0,0,0" VerticalAlignment="Center"/>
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


class ColumnWindow(forms.WPFWindow):
    def __init__(self, doc, uidoc):
        forms.WPFWindow.__init__(self, SHELL_XAML, literal_string=True)
        self.doc = doc
        self.uidoc = uidoc
        self.style_box = self.FindName("styleBox")
        self.info_box = self.FindName("infoBox")
        for _key, label in STYLES:
            self.style_box.Items.Add(label)
        self.style_box.SelectedIndex = 0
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
        idx = self.style_box.SelectedIndex
        if idx < 0 or idx >= len(STYLES):
            idx = 0
        p = default_params()
        p["style"] = STYLES[idx][0]
        p["style_label"] = STYLES[idx][1]
        p["W"] = self._num("wBox", p["W"])
        p["D"] = self._num("dBox", p["D"])
        p["H"] = self._num("hBox", p["H"])
        p["base_h"] = self._num("basehBox", p["base_h"])
        p["base_w"] = self._num("basewBox", p["base_w"])
        p["cap_h"] = self._num("caphBox", p["cap_h"])
        p["cap_w"] = self._num("capwBox", p["cap_w"])
        p["band_t"] = self._num("bandtBox", p["band_t"])
        p["band_out"] = self._num("bandoBox", p["band_out"])
        p["spacing"] = self._num("spacingBox", p["spacing"])
        try:
            p["use_sel"] = bool(self.FindName("useSelBox").IsChecked)
        except Exception:
            p["use_sel"] = True
        try:
            p["del_old"] = bool(self.FindName("delOldBox").IsChecked)
        except Exception:
            p["del_old"] = False
        return p

    def _check(self, params):
        if params["W"] <= 0 or params["D"] <= 0 or params["H"] <= 0:
            return u"柱身宽/深与总高必须大于 0。"
        if params["base_h"] + params["cap_h"] >= params["H"]:
            return u"柱础高 + 柱帽高 ≥ 总高，柱身没有高度。"
        if params["base_w"] <= 0 or params["cap_w"] <= 0:
            return u"柱础宽与柱帽宽必须大于 0。"
        if params["band_t"] <= 0:
            return u"装饰带宽必须大于 0。"
        if params["spacing"] < 0:
            return u"沿线布柱间距不能为负数。"
        return None

    def _collect(self):
        cols = selected_columns(self.uidoc, self.doc)
        paths = selected_paths(self.uidoc, self.doc)
        return cols, paths

    def _describe(self, cols, paths, params):
        lines = []
        if cols:
            lines.append(u"选中柱 %d 根（原位生成；%s）。" % (
                len(cols), u"使用选中柱实际尺寸" if params["use_sel"] else u"使用上方参数尺寸"))
            for (label, cx, cy, _ux, _uy, W, D, H, _z0, _el) in cols[:12]:
                lines.append(u"  %s：宽 %.0f × 深 %.0f × 高 %.0f mm" % (
                    label, W * FT_TO_MM, D * FT_TO_MM, H * FT_TO_MM))
            if len(cols) > 12:
                lines.append(u"  … 其余 %d 根" % (len(cols) - 12))
        if paths:
            spacing = params["spacing"]
            tot = 0
            for (label, pts, _z0) in paths:
                cum = cumulative(pts)
                total = cum[-1]
                if spacing <= 0.0:
                    n = len(pts)
                else:
                    n = 0
                    d = 0.0
                    sft = spacing * MM_TO_FT
                    while d < total - 1e-6:
                        n += 1
                        d += sft
                    n += 1
                tot += n
                lines.append(u"  %s：长 %.0f mm，布柱 %d 根" % (label, total * FT_TO_MM, n))
            lines.append(u"沿线布柱合计 %d 根。" % tot)
        if not cols and not paths:
            lines.append(u"没有选中柱或路径。\n请先选中：① 已有的建筑柱/结构柱；或 ② 模型线/详图线/墙中心线。")
        return u"\n".join(lines)

    def _on_preview(self, sender, args):
        try:
            cols, paths = self._collect()
            params = self._params()
            err = self._check(params)
            if err:
                self.info_box.Text = err
                return
            self.info_box.Text = self._describe(cols, paths, params)
        except Exception:
            self.info_box.Text = u"预览出错：\n%s" % traceback.format_exc().splitlines()[-1]

    def _on_go(self, sender, args):
        try:
            cols, paths = self._collect()
            if not cols and not paths:
                forms.alert(u"请先在模型里选中已有的柱，或选中路径（模型线 / 详图线 / 墙中心线）。", title=u"柱子生成")
                return
            params = self._params()
            err = self._check(params)
            if err:
                forms.alert(err, title=u"柱子生成", warn_icon=True)
                return
            created, failures, deleted = build_all(self.doc, cols, paths, params)
            log_line(u"style=%s cols=%d paths=%d created=%d deleted=%d fail=%d" % (
                params["style"], len(cols), len(paths), len(created), deleted, len(failures)))
            lines = [u"生成完成：%d 根柱（DirectShape），失败 %d 条；删除原柱 %d 根。" % (
                len(created), len(failures), deleted)]
            if failures:
                lines.append(u"失败明细：")
                for (label, msg) in failures[:8]:
                    lines.append(u"  %s：%s" % (label, msg))
            lines.append(u"生成结果为常规模型（DirectShape），可单独删除，Ctrl+Z 整体撤销。")
            text = u"\n".join(lines)
            self.info_box.Text = text
            forms.alert(text, title=u"柱子生成")
        except Exception:
            tb = traceback.format_exc()
            log_line(u"EXC " + tb)
            forms.alert(u"柱子生成出错：\n%s" % tb.splitlines()[-1], title=u"柱子生成", warn_icon=True)

    def _on_close(self, sender, args):
        try:
            self.Close()
        except Exception:
            pass


def main():
    doc = active_doc()
    if doc is None:
        forms.alert(u"请先打开一个项目。", title=u"柱子生成")
        return
    uidoc = revit.uidoc
    window = ColumnWindow(doc, uidoc)
    window.ShowDialog()


try:
    main()
except Exception:
    tb = traceback.format_exc()
    log_line(u"FATAL " + tb)
    try:
        output.print_md(u"柱子生成出错：\n\n```\n%s\n```" % tb)
    except Exception:
        pass
    try:
        forms.alert(u"柱子生成出错：\n%s" % tb.splitlines()[-1], title=u"柱子生成", warn_icon=True)
    except Exception:
        pass
