# -*- coding: utf-8 -*-
"""六吨工具箱 · 道路生成（路面 + 标线）

沿选中的路径（模型线 / 详图线 / 墙中心线，可多选）生成道路：
    路面（矩形截面拉伸）+ 标线（中心虚线 / 两侧边线 / 停止线 / 斑马线）
结果：每条路径两个 DirectShape（道路-路面 / 道路-标线），可分别删除，Ctrl+Z 整体撤销。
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
LOG_PATH = r"C:\Users\cyl\Documents\deepseek-harness\default-workspace\_道路生成日志.txt"
FT_TO_MM = 304.8
MM_TO_FT = 1.0 / FT_TO_MM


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


# ---------------- 路径 ----------------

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


def offset_segment(p1, p2, offset_ft):
    """把线段沿法向偏移 offset_ft（左正右负）。"""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None
    nx = -dy / length
    ny = dx / length
    return ((p1[0] + nx * offset_ft, p1[1] + ny * offset_ft),
            (p2[0] + nx * offset_ft, p2[1] + ny * offset_ft),
            (nx, ny), length)


# ---------------- 参数 ----------------

def default_params():
    return {
        "W": 7000.0,
        "thk": 200.0,
        "edge_on": True,
        "edge_w": 150.0,
        "edge_in": 300.0,
        "dash_on": True,
        "dash_len": 3000.0,
        "dash_gap": 6000.0,
        "dash_w": 150.0,
        "stop_on": True,
        "stop_off": 1500.0,
        "stop_w": 400.0,
        "zebra_on": True,
        "zebra_len": 4000.0,
        "zebra_w": 450.0,
        "zebra_gap": 600.0,
        "zebra_off": 600.0,
        "mark_t": 6.0,
    }


def count_path(pts, params):
    cum = cumulative(pts)
    total = cum[-1]
    W = params["W"] * MM_TO_FT
    dash_len = max(params["dash_len"], 1.0) * MM_TO_FT
    dash_gap = max(params["dash_gap"], 0.0) * MM_TO_FT
    n_dash = 0
    if params["dash_on"] and dash_len > 0:
        d = 0.0
        step = dash_len + dash_gap
        while d + dash_len <= total + 1e-6:
            n_dash += 1
            d += step
    n_zebra = 0
    if params["zebra_on"]:
        inner = W - 2.0 * params["edge_in"] * MM_TO_FT
        sw = params["zebra_w"] * MM_TO_FT
        sg = params["zebra_gap"] * MM_TO_FT
        if sw > 0 and sw + sg > 0 and inner > sw:
            n_zebra = max(1, int((inner + sg) / (sw + sg)))
    return {
        "length_mm": total * FT_TO_MM,
        "segs": len(pts) - 1,
        "dashes": n_dash,
        "zebra": n_zebra,
    }


def build_path_solids(pts, z0, params):
    """返回 (surface_solids, mark_solids)。"""
    surface = []
    marks = []
    W = params["W"] * MM_TO_FT
    thk = max(params["thk"], 1.0) * MM_TO_FT
    mark_t = max(params["mark_t"], 1.0) * MM_TO_FT
    mark_z = z0 + 0.5 * MM_TO_FT  # 略高于路面，避免共面闪烁
    edge_in = params["edge_in"] * MM_TO_FT
    edge_w = max(params["edge_w"], 1.0) * MM_TO_FT
    dash_w = max(params["dash_w"], 1.0) * MM_TO_FT

    # 1) 路面：每段一根矩形拉伸（相邻段重叠，转角自然闭合）
    for i in range(len(pts) - 1):
        s = member_solid(pts[i], pts[i + 1], W, z0 - thk, thk)
        if s is not None:
            surface.append(s)
    # 转角处补一小块方形补丁（用两端垂线交叉的方块）
    for i in range(1, len(pts) - 1):
        # 在顶点处放一个 W×W 的方块，旋转对齐前后切线中任意一条
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        L = math.hypot(dx, dy) or 1.0
        s = oriented_box(pts[i][0], pts[i][1], dx / L, dy / L, W, W, z0 - thk, thk)
        if s is not None:
            surface.append(s)

    if not params["edge_on"] and not params["dash_on"] and not params["stop_on"] and not params["zebra_on"]:
        return surface, marks

    cum = cumulative(pts)
    total = cum[-1]

    # 2) 两侧边线
    if params["edge_on"] and W > 2.0 * (edge_in + edge_w):
        off = W / 2.0 - edge_in - edge_w / 2.0
        for i in range(len(pts) - 1):
            for sign in (1.0, -1.0):
                item = offset_segment(pts[i], pts[i + 1], sign * off)
                if item is None:
                    continue
                a, b, _n, L = item
                ux = (b[0] - a[0]) / L
                uy = (b[1] - a[1]) / L
                a2 = (a[0] - ux * edge_w / 2.0, a[1] - uy * edge_w / 2.0)
                b2 = (b[0] + ux * edge_w / 2.0, b[1] + uy * edge_w / 2.0)
                s = member_solid(a2, b2, edge_w, mark_z, mark_t)
                if s is not None:
                    marks.append(s)

    # 3) 中心虚线
    if params["dash_on"]:
        dash_len = max(params["dash_len"], 1.0) * MM_TO_FT
        dash_gap = max(params["dash_gap"], 0.0) * MM_TO_FT
        step = dash_len + dash_gap
        d = 0.0
        while d + dash_len <= total + 1e-6:
            x1, y1, ux, uy = at_distance(pts, cum, d)
            x2, y2, _ux2, _uy2 = at_distance(pts, cum, d + dash_len)
            s = member_solid((x1, y1), (x2, y2), dash_w, mark_z, mark_t)
            if s is not None:
                marks.append(s)
            if step <= 1e-6:
                break
            d += step

    inner = W - 2.0 * edge_in
    if inner <= 1.0:
        return surface, marks

    # 4) 停止线 + 5) 斑马线（都在路径末端附近）
    end_d = total
    if params["stop_on"]:
        stop_off = params["stop_off"] * MM_TO_FT
        stop_w = max(params["stop_w"], 1.0) * MM_TO_FT
        d = total - stop_off
        if d < 0.0:
            d = total * 0.5
        x, y, ux, uy = at_distance(pts, cum, d)
        nx, ny = -uy, ux
        s = oriented_box(x, y, nx, ny, inner, stop_w, mark_z, mark_t)
        if s is not None:
            marks.append(s)
        end_d = d - stop_w / 2.0

    if params["zebra_on"]:
        zebra_len = max(params["zebra_len"], 1.0) * MM_TO_FT
        sw = max(params["zebra_w"], 1.0) * MM_TO_FT
        sg = max(params["zebra_gap"], 0.0) * MM_TO_FT
        zebra_off = max(params["zebra_off"], 0.0) * MM_TO_FT
        d_mid = end_d - zebra_off - zebra_len / 2.0
        if d_mid < 0.0:
            d_mid = total * 0.5
        x, y, ux, uy = at_distance(pts, cum, d_mid)
        nx, ny = -uy, ux
        step = sw + sg
        if step > 1e-6 and inner > sw:
            n = max(1, int((inner + sg) / step))
            used = n * sw + (n - 1) * sg
            start = -used / 2.0 + sw / 2.0
            for i in range(n):
                lat = start + i * step
                s = oriented_box(x + nx * lat, y + ny * lat, ux, uy, zebra_len, sw, mark_z, mark_t)
                if s is not None:
                    marks.append(s)
    return surface, marks


def make_ds(doc, solids, name):
    cat = ElementId(BuiltInCategory.OST_GenericModel)
    shape_list = DotNetList[GeometryObject]()
    for s in solids:
        shape_list.Add(s)
    ds = DirectShape.CreateElement(doc, cat)
    try:
        ds.ApplicationId = u"liudun-toolbox"
        ds.ApplicationDataId = u"road"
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


def build_all(doc, paths, params):
    created = []
    failures = []
    tx = Transaction(doc, u"道路生成")
    tx.Start()
    try:
        for (label, pts, z0) in paths:
            try:
                surface, marks = build_path_solids(pts, z0, params)
                n = 0
                if surface:
                    ds = make_ds(doc, surface, u"道路-路面")
                    created.append(ds.Id)
                    n += len(surface)
                if marks:
                    ds = make_ds(doc, marks, u"道路-标线")
                    created.append(ds.Id)
                    n += len(marks)
                if n == 0:
                    failures.append((label, u"没有生成任何构件"))
            except Exception as ex:
                failures.append((label, u"%s" % ex))
        tx.Commit()
    except Exception:
        tx.RollBack()
        raise
    return created, failures


def describe_paths(paths, params):
    lines = []
    tot_len = 0.0
    tot_dash = 0
    tot_zebra = 0
    for (label, pts, _z0) in paths:
        info = count_path(pts, params)
        tot_len += info["length_mm"]
        tot_dash += info["dashes"]
        tot_zebra += info["zebra"]
        lines.append(u"%s   长 %.0f mm · %d 段 · 中心虚线 %d 段 · 斑马线 %d 条" % (
            label, info["length_mm"], info["segs"], info["dashes"], info["zebra"]))
    head = u"路径 %d 条，总长 %.0f mm；中心虚线 %d 段，斑马线 %d 条。" % (
        len(paths), tot_len, tot_dash, tot_zebra)
    return u"\n".join([head] + lines)


# ---------------- UI ----------------

SHELL_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="道路生成（路面 + 标线）" Height="680" Width="600" MinWidth="560" MinHeight="620"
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
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <TextBlock Grid.Row="0" TextWrapping="Wrap" Foreground="#FF66707F" Margin="0,0,0,8"
               Text="先选中路径（模型线 / 详图线 / 墙中心线），再点「预览」或「生成」。路面与标线各一个常规模型实体，可分别删除，Ctrl+Z 整体撤销。"/>

    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="路宽 (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="wBox" Width="80" Height="26" Text="7000" VerticalContentAlignment="Center"/>
      <TextBlock Text="路面厚 (mm)" VerticalAlignment="Center" Width="110" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="thkBox" Width="80" Height="26" Text="200" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="2" Orientation="Horizontal" Margin="0,0,0,6">
      <CheckBox x:Name="edgeOn" Content="两侧边线" IsChecked="True" VerticalAlignment="Center"/>
      <TextBlock Text="线宽 (mm)" VerticalAlignment="Center" Width="80" Margin="12,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="edgewBox" Width="64" Height="26" Text="150" VerticalContentAlignment="Center"/>
      <TextBlock Text="内缩 (mm)" VerticalAlignment="Center" Width="84" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="edgeinBox" Width="64" Height="26" Text="300" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="3" Orientation="Horizontal" Margin="0,0,0,6">
      <CheckBox x:Name="dashOn" Content="中心虚线" IsChecked="True" VerticalAlignment="Center"/>
      <TextBlock Text="虚线长 (mm)" VerticalAlignment="Center" Width="84" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="dashlenBox" Width="64" Height="26" Text="3000" VerticalContentAlignment="Center"/>
      <TextBlock Text="间距 (mm)" VerticalAlignment="Center" Width="80" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="dashgapBox" Width="64" Height="26" Text="6000" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="4" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="虚线宽 (mm)" VerticalAlignment="Center" Width="110" Foreground="#FF263043"/>
      <TextBox x:Name="dashwBox" Width="80" Height="26" Text="150" VerticalContentAlignment="Center"/>
      <TextBlock Text="标线厚 (mm)" VerticalAlignment="Center" Width="110" Margin="14,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="markthkBox" Width="80" Height="26" Text="6" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="5" Orientation="Horizontal" Margin="0,0,0,6">
      <CheckBox x:Name="stopOn" Content="停止线" IsChecked="True" VerticalAlignment="Center"/>
      <TextBlock Text="距端点 (mm)" VerticalAlignment="Center" Width="84" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="stopoffBox" Width="64" Height="26" Text="1500" VerticalContentAlignment="Center"/>
      <TextBlock Text="线宽 (mm)" VerticalAlignment="Center" Width="80" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="stopwBox" Width="64" Height="26" Text="400" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="6" Orientation="Horizontal" Margin="0,0,0,6">
      <CheckBox x:Name="zebraOn" Content="斑马线" IsChecked="True" VerticalAlignment="Center"/>
      <TextBlock Text="长度 (mm)" VerticalAlignment="Center" Width="70" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="zebralenBox" Width="64" Height="26" Text="4000" VerticalContentAlignment="Center"/>
      <TextBlock Text="条宽 (mm)" VerticalAlignment="Center" Width="70" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="zebrawBox" Width="64" Height="26" Text="450" VerticalContentAlignment="Center"/>
      <TextBlock Text="条距 (mm)" VerticalAlignment="Center" Width="70" Margin="8,0,0,0" Foreground="#FF263043"/>
      <TextBox x:Name="zebragapBox" Width="56" Height="26" Text="600" VerticalContentAlignment="Center"/>
    </StackPanel>

    <StackPanel Grid.Row="7" Orientation="Horizontal" Margin="0,0,0,6">
      <TextBlock Text="斑马线距停止线 (mm)" VerticalAlignment="Center" Width="160" Foreground="#FF263043"/>
      <TextBox x:Name="zebraoffBox" Width="80" Height="26" Text="600" VerticalContentAlignment="Center"/>
    </StackPanel>

    <TextBox x:Name="infoBox" Grid.Row="10" IsReadOnly="True" TextWrapping="Wrap"
             VerticalScrollBarVisibility="Auto" Background="#FFFFFFFF"
             Foreground="#FF263043" BorderBrush="#FFBFC8D6" Margin="0,4,0,0"/>

    <StackPanel Grid.Row="11" Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,10,0,0">
      <Button x:Name="btnPreview" Content="预览" Width="88" Height="32" Margin="0,0,8,0"/>
      <Button x:Name="btnGo" Content="生成" Width="100" Height="32" FontWeight="Bold" Margin="0,0,8,0"/>
      <Button x:Name="btnClose" Content="关闭" Width="88" Height="32"/>
    </StackPanel>
  </Grid>
</Window>
"""


class RoadWindow(forms.WPFWindow):
    def __init__(self, doc, uidoc):
        forms.WPFWindow.__init__(self, SHELL_XAML, literal_string=True)
        self.doc = doc
        self.uidoc = uidoc
        self.info_box = self.FindName("infoBox")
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

    def _flag(self, name, default=True):
        box = self.FindName(name)
        try:
            return bool(box.IsChecked)
        except Exception:
            return default

    def _params(self):
        p = default_params()
        p["W"] = self._num("wBox", p["W"])
        p["thk"] = self._num("thkBox", p["thk"])
        p["edge_on"] = self._flag("edgeOn", True)
        p["edge_w"] = self._num("edgewBox", p["edge_w"])
        p["edge_in"] = self._num("edgeinBox", p["edge_in"])
        p["dash_on"] = self._flag("dashOn", True)
        p["dash_len"] = self._num("dashlenBox", p["dash_len"])
        p["dash_gap"] = self._num("dashgapBox", p["dash_gap"])
        p["dash_w"] = self._num("dashwBox", p["dash_w"])
        p["mark_t"] = self._num("markthkBox", p["mark_t"])
        p["stop_on"] = self._flag("stopOn", True)
        p["stop_off"] = self._num("stopoffBox", p["stop_off"])
        p["stop_w"] = self._num("stopwBox", p["stop_w"])
        p["zebra_on"] = self._flag("zebraOn", True)
        p["zebra_len"] = self._num("zebralenBox", p["zebra_len"])
        p["zebra_w"] = self._num("zebrawBox", p["zebra_w"])
        p["zebra_gap"] = self._num("zebragapBox", p["zebra_gap"])
        p["zebra_off"] = self._num("zebraoffBox", p["zebra_off"])
        return p

    def _check(self, params):
        if params["W"] <= 0 or params["thk"] <= 0:
            return u"路宽与路面厚必须大于 0。"
        if params["edge_on"] and params["edge_w"] <= 0:
            return u"边线宽必须大于 0。"
        if params["edge_on"] and params["W"] <= 2.0 * params["edge_in"]:
            return u"边线内缩 × 2 ≥ 路宽，边线没有位置。"
        if params["dash_on"] and (params["dash_len"] <= 0 or params["dash_w"] <= 0):
            return u"虚线长与虚线宽必须大于 0。"
        if params["mark_t"] <= 0:
            return u"标线厚必须大于 0。"
        if params["zebra_on"] and (params["zebra_len"] <= 0 or params["zebra_w"] <= 0):
            return u"斑马线长度与条宽必须大于 0。"
        return None

    def _on_preview(self, sender, args):
        try:
            paths = selected_paths(self.uidoc, self.doc)
            if not paths:
                self.info_box.Text = u"没有选中可用的路径。\n请先在模型里选中模型线 / 详图线 / 墙中心线，再点「预览」。"
                return
            params = self._params()
            err = self._check(params)
            if err:
                self.info_box.Text = err
                return
            self.info_box.Text = describe_paths(paths, params)
        except Exception:
            self.info_box.Text = u"预览出错：\n%s" % traceback.format_exc().splitlines()[-1]

    def _on_go(self, sender, args):
        try:
            paths = selected_paths(self.uidoc, self.doc)
            if not paths:
                forms.alert(u"请先在模型里选中路径（模型线 / 详图线 / 墙中心线）。", title=u"道路生成")
                return
            params = self._params()
            err = self._check(params)
            if err:
                forms.alert(err, title=u"道路生成", warn_icon=True)
                return
            text = describe_paths(paths, params)
            created, failures = build_all(self.doc, paths, params)
            log_line(u"paths=%d created=%d fail=%d" % (len(paths), len(created), len(failures)))
            lines = [u"生成完成：%d 个实体（DirectShape），失败 %d 条。" % (len(created), len(failures)), text]
            if failures:
                lines.append(u"失败明细：")
                for (label, msg) in failures[:8]:
                    lines.append(u"  %s：%s" % (label, msg))
            lines.append(u"路面与标线都是常规模型实体，可分别删除，Ctrl+Z 整体撤销。")
            result_text = u"\n".join(lines)
            self.info_box.Text = result_text
            forms.alert(result_text, title=u"道路生成")
        except Exception:
            tb = traceback.format_exc()
            log_line(u"EXC " + tb)
            forms.alert(u"道路生成出错：\n%s" % tb.splitlines()[-1], title=u"道路生成", warn_icon=True)

    def _on_close(self, sender, args):
        try:
            self.Close()
        except Exception:
            pass


def main():
    doc = active_doc()
    if doc is None:
        forms.alert(u"请先打开一个项目。", title=u"道路生成")
        return
    uidoc = revit.uidoc
    window = RoadWindow(doc, uidoc)
    window.ShowDialog()


try:
    main()
except Exception:
    tb = traceback.format_exc()
    log_line(u"FATAL " + tb)
    try:
        output.print_md(u"道路生成出错：\n\n```\n%s\n```" % tb)
    except Exception:
        pass
    try:
        forms.alert(u"道路生成出错：\n%s" % tb.splitlines()[-1], title=u"道路生成", warn_icon=True)
    except Exception:
        pass
