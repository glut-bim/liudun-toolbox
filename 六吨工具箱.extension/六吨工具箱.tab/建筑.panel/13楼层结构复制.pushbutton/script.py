# -*- coding: utf-8 -*-
"""楼层结构复制：把源楼层的模型构件批量复制到选中的目标楼层（自动重映射标高与相对偏移）。"""
import datetime
import traceback

import clr  # noqa
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List as DotNetList  # noqa

from Autodesk.Revit.DB import (  # noqa
    BuiltInCategory,
    CategoryType,
    CopyPasteOptions,
    ElementId,
    ElementLevelFilter,
    ElementTransformUtils,
    FilteredElementCollector,
    Level,
    StorageType,
    SubTransaction,
    Transaction,
    Transform,
    XYZ,
)

from pyrevit import forms, revit, script  # noqa

output = script.get_output()
LOG_PATH = r"C:\Users\cyl\Documents\deepseek-harness\default-workspace\_楼层结构复制日志.txt"
FT_TO_MM = 304.8
LEVEL_TOL = 3.0 / FT_TO_MM

EXCLUDE_NAMES = (
    "OST_Levels", "OST_Grids", "OST_Rebar", "OST_CurtainWallMullions",
    "OST_CurtainWallPanels", "OST_Rooms", "OST_Areas", "OST_Spaces", "OST_Mass",
)
STRUCT_NAMES = (
    "OST_Walls", "OST_Floors", "OST_Columns", "OST_StructuralColumns",
    "OST_StructuralFraming", "OST_StructuralFoundation", "OST_StructuralTruss", "OST_Roofs",
)
SCOPES = (
    ("all", u"全部模型构件"),
    ("struct", u"仅结构主体（墙/楼板/柱/梁/基础）"),
    ("selected", u"当前选中的构件"),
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
        name = el.Name
        if name:
            return name
    except Exception:
        pass
    try:
        doc = el.Document
        if doc is not None:
            t = doc.GetElement(el.GetTypeId())
            if t is not None and t.Name:
                return t.Name
    except Exception:
        pass
    try:
        return u"#%d" % el.Id.IntegerValue
    except Exception:
        return u"(未知)"


def bic(name):
    try:
        return getattr(BuiltInCategory, name)
    except Exception:
        return None


def cat_id_set(names):
    result = set()
    for name in names:
        value = bic(name)
        if value is None:
            continue
        try:
            result.add(int(value))
        except Exception:
            pass
    return result


def cat_id_of(el):
    try:
        cat = el.Category
        if cat is None:
            return -1
        return cat.Id.IntegerValue
    except Exception:
        return -1


def type_id_of(el):
    try:
        t = el.GetTypeId()
        if t is None:
            return -1
        return t.IntegerValue
    except Exception:
        return -1


def on_level(el, level):
    try:
        lid = el.LevelId
        if lid is not None and lid.IntegerValue > 0:
            return lid.IntegerValue == level.Id.IntegerValue
    except Exception:
        pass
    try:
        for p in el.Parameters:
            if p.StorageType == StorageType.ElementId:
                v = p.AsElementId()
                if v is not None and v.IntegerValue == level.Id.IntegerValue:
                    return True
    except Exception:
        pass
    return False


def eligible(el, scope, excl_ids, struct_ids, src_level):
    if el is None:
        return False
    if not on_level(el, src_level):
        return False
    try:
        if el.OwnerViewId is not None and el.OwnerViewId.IntegerValue != -1:
            return False
    except Exception:
        pass
    try:
        if el.GroupId is not None and el.GroupId.IntegerValue != -1:
            return False
    except Exception:
        pass
    try:
        cat = el.Category
        if cat is None:
            return False
        if cat.CategoryType != CategoryType.Model:
            return False
    except Exception:
        return False
    cid = cat_id_of(el)
    if cid in excl_ids:
        return False
    if scope == "struct" and cid not in struct_ids:
        return False
    return True


def all_levels(doc):
    out = []
    try:
        collector = FilteredElementCollector(doc).OfClass(Level)
        for lv in collector:
            try:
                z = lv.Elevation
            except Exception:
                continue
            out.append((lv, z * FT_TO_MM))
    except Exception:
        pass
    out.sort(key=lambda item: item[1])
    return out


def collect_source(doc, uidoc, src_level, scope, excl_ids, struct_ids):
    result = []
    seen = set()

    def add(el):
        if el is None:
            return
        try:
            iid = el.Id.IntegerValue
        except Exception:
            return
        if iid in seen:
            return
        if eligible(el, scope, excl_ids, struct_ids, src_level):
            seen.add(iid)
            result.append(el)

    if scope == "selected":
        try:
            sel = list(uidoc.Selection.GetElementIds())
        except Exception:
            sel = []
        for sid in sel:
            el = doc.GetElement(sid)
            if el is None:
                continue
            add(el)
            try:
                host = el.Host
                if host is not None:
                    add(host)
            except Exception:
                pass
        return result

    try:
        collector = FilteredElementCollector(doc).WhereElementIsNotElementType().WherePasses(
            ElementLevelFilter(src_level.Id))
    except Exception:
        collector = FilteredElementCollector(doc).WhereElementIsNotElementType()
    for el in collector:
        add(el)
    return result


def el_center(el):
    try:
        bb = el.get_BoundingBox(None)
        if bb is not None and bb.Min is not None and bb.Max is not None:
            return ((bb.Min.X + bb.Max.X) / 2.0,
                    (bb.Min.Y + bb.Max.Y) / 2.0,
                    (bb.Min.Z + bb.Max.Z) / 2.0)
    except Exception:
        pass
    try:
        loc = el.Location
        if loc is not None:
            pt = loc.Point
            if pt is not None:
                return (pt.X, pt.Y, pt.Z)
    except Exception:
        pass
    return None


def is_level(x):
    if x is None:
        return False
    try:
        if x.GetType().Name == "Level":
            return True
    except Exception:
        pass
    try:
        return isinstance(x, Level)
    except Exception:
        return False


def find_level_near(levels, elev):
    best = None
    best_d = None
    for lv in levels:
        try:
            d = abs(lv.Elevation - elev)
        except Exception:
            continue
        if d <= LEVEL_TOL and (best is None or d < best_d):
            best = lv
            best_d = d
    return best


def map_level_ref(old_eid, old_elev, src_id_int, tgt_id_int, dz, levels):
    if old_eid == src_id_int:
        return tgt_id_int
    near = find_level_near(levels, old_elev + dz)
    if near is not None:
        return near.Id.IntegerValue
    return None


def snapshot_params(el, doc):
    snap = {"doubles": {}, "levels": {}, "center": el_center(el)}
    try:
        params = list(el.Parameters)
    except Exception:
        params = []
    for p in params:
        try:
            if p.IsReadOnly:
                continue
            st = p.StorageType
            if st == StorageType.Double:
                snap["doubles"][p.Id.IntegerValue] = p.AsDouble()
            elif st == StorageType.ElementId:
                v = p.AsElementId()
                if v is None or v.IntegerValue <= 0:
                    continue
                ref = doc.GetElement(v)
                if is_level(ref):
                    snap["levels"][p.Id.IntegerValue] = (v.IntegerValue, ref.Elevation)
        except Exception:
            continue
    return snap


def fix_copied_element(cp, snap, src_level, tgt_level, levels, dz, stats):
    src_id_int = src_level.Id.IntegerValue
    tgt_id_int = tgt_level.Id.IntegerValue
    try:
        params = list(cp.Parameters)
    except Exception:
        return
    for p in params:
        try:
            if p.IsReadOnly:
                continue
            if p.StorageType != StorageType.ElementId:
                continue
            pid = p.Id.IntegerValue
            if pid not in snap["levels"]:
                continue
            old_eid, old_elev = snap["levels"][pid]
            cur = p.AsElementId()
            if cur is None or cur.IntegerValue != old_eid:
                continue
            new_eid = map_level_ref(old_eid, old_elev, src_id_int, tgt_id_int, dz, levels)
            if new_eid is None:
                stats["unmapped"] += 1
                continue
            if new_eid != old_eid:
                p.Set(ElementId(new_eid))
        except Exception:
            continue
    for p in params:
        try:
            if p.IsReadOnly:
                continue
            if p.StorageType != StorageType.Double:
                continue
            pid = p.Id.IntegerValue
            if pid not in snap["doubles"]:
                continue
            want = snap["doubles"][pid]
            cur = p.AsDouble()
            if abs(cur - want) > 1e-6:
                p.Set(want)
        except Exception:
            continue


def level_signatures(doc, level, excl_ids):
    sig = {}
    try:
        collector = FilteredElementCollector(doc).WhereElementIsNotElementType().WherePasses(
            ElementLevelFilter(level.Id))
        for el in collector:
            try:
                cat = el.Category
                if cat is None or cat.CategoryType != CategoryType.Model:
                    continue
                if cat.Id.IntegerValue in excl_ids:
                    continue
                c = el_center(el)
                if c is None:
                    continue
                key = (cat_id_of(el), type_id_of(el))
                sig.setdefault(key, []).append((c[0] * FT_TO_MM, c[1] * FT_TO_MM))
            except Exception:
                continue
    except Exception:
        pass
    return sig


def has_similar(sig_map, el, tol_mm):
    c = el_center(el)
    if c is None:
        return False
    key = (cat_id_of(el), type_id_of(el))
    pts = sig_map.get(key)
    if not pts:
        return False
    x = c[0] * FT_TO_MM
    y = c[1] * FT_TO_MM
    for (px, py) in pts:
        if abs(px - x) <= tol_mm and abs(py - y) <= tol_mm:
            return True
    return False


def apply_fixes(doc, src_elems, new_els, snaps, dz, src_level, tgt_level, levels, stats):
    buckets = {}
    for el in src_elems:
        snap = snaps.get(el.Id.IntegerValue)
        if snap is None or snap.get("center") is None:
            continue
        key = (cat_id_of(el), type_id_of(el))
        buckets.setdefault(key, []).append(el)
    used = set()
    for cp in new_els:
        cp_c = el_center(cp)
        key = (cat_id_of(cp), type_id_of(cp))
        cand = buckets.get(key)
        if not cand or cp_c is None:
            continue
        best = None
        best_score = None
        for s in cand:
            sid = s.Id.IntegerValue
            if sid in used:
                continue
            snap = snaps.get(sid)
            sc = snap.get("center") if snap else None
            if sc is None:
                continue
            dx = abs(cp_c[0] - sc[0]) * FT_TO_MM
            dy = abs(cp_c[1] - sc[1]) * FT_TO_MM
            if dx > 60.0 or dy > 60.0:
                continue
            dshift = abs((cp_c[2] - sc[2]) - dz) * FT_TO_MM
            dzero = abs(cp_c[2] - sc[2]) * FT_TO_MM
            dzmm = min(dshift, dzero)
            if dzmm > 60.0:
                continue
            score = dx + dy + dzmm
            if best_score is None or score < best_score:
                best = s
                best_score = score
        if best is None:
            continue
        used.add(best.Id.IntegerValue)
        snap = snaps.get(best.Id.IntegerValue)
        fix_copied_element(cp, snap, src_level, tgt_level, levels, dz, stats)
        try:
            c_after = el_center(cp)
            if c_after is not None:
                dz_mm = (c_after[2] - snap["center"][2]) * FT_TO_MM
                if abs(dz_mm - dz * FT_TO_MM) > 50.0:
                    stats["z_warn"] += 1
        except Exception:
            pass


def copy_batch(doc, elems, dz, src_level, tgt_level, levels, snaps, stats):
    if not elems:
        return []
    sub = SubTransaction(doc)
    sub.Start()
    err = None
    try:
        id_list = DotNetList[ElementId]()
        for el in elems:
            id_list.Add(el.Id)
        new_ids = ElementTransformUtils.CopyElements(
            doc, id_list, doc,
            Transform.CreateTranslation(XYZ(0.0, 0.0, dz)),
            CopyPasteOptions())
        new_els = []
        for nid in list(new_ids):
            el2 = doc.GetElement(nid)
            if el2 is not None:
                new_els.append(el2)
        apply_fixes(doc, elems, new_els, snaps, dz, src_level, tgt_level, levels, stats)
        sub.Commit()
        return new_els
    except Exception:
        err = traceback.format_exc().splitlines()[-1]
        try:
            sub.RollBack()
        except Exception:
            pass
    if len(elems) == 1:
        stats["fail"] += 1
        stats["failures"].append(u"%s：%s" % (safe_name(elems[0]), err))
        return []
    mid = len(elems) // 2
    left = copy_batch(doc, elems[:mid], dz, src_level, tgt_level, levels, snaps, stats)
    right = copy_batch(doc, elems[mid:], dz, src_level, tgt_level, levels, snaps, stats)
    return left + right


def copy_to_target(doc, src_level, tgt_level, source_elems, skip_dupes, levels, excl_ids, struct_ids):
    dz = tgt_level.Elevation - src_level.Elevation
    stats = {"copied": 0, "skipped": 0, "fail": 0, "z_warn": 0, "unmapped": 0,
             "failures": [], "new_ids": []}
    todo = list(source_elems)
    if skip_dupes:
        sig = level_signatures(doc, tgt_level, excl_ids)
        kept = []
        for el in todo:
            try:
                if has_similar(sig, el, 50.0):
                    stats["skipped"] += 1
                    continue
            except Exception:
                pass
            kept.append(el)
        todo = kept
    if not todo:
        return stats
    snaps = {}
    for el in todo:
        try:
            snaps[el.Id.IntegerValue] = snapshot_params(el, doc)
        except Exception:
            continue
    new_els = copy_batch(doc, todo, dz, src_level, tgt_level, levels, snaps, stats)
    stats["copied"] = len(new_els)
    stats["new_ids"] = [e.Id for e in new_els]
    return stats


def summarize(elems):
    counts = {}
    for el in elems:
        try:
            cat = el.Category
            name = cat.Name if cat is not None else u"(无类别)"
        except Exception:
            name = u"(无类别)"
        counts[name] = counts.get(name, 0) + 1
    rows = sorted(counts.items(), key=lambda kv: -kv[1])
    text = u"共 %d 个构件" % len(elems)
    if rows:
        parts = []
        for name, n in rows[:12]:
            parts.append(u"%s %d" % (name, n))
        text += u"：" + u"、".join(parts)
        if len(rows) > 12:
            text += u" 等 %d 类" % len(rows)
    return text


def run_copy(doc, uidoc, src_level, target_levels, source_elems, skip_dupes, levels, excl_ids, struct_ids):
    lines = []
    lines.append(u"源楼层：%s" % safe_name(src_level))
    lines.append(u"源构件：%s" % summarize(source_elems))
    total_copied = 0
    total_skipped = 0
    total_fail = 0
    last_ids = []
    tx = Transaction(doc, u"楼层结构复制")
    tx.Start()
    try:
        for tgt in target_levels:
            stats = copy_to_target(doc, src_level, tgt, source_elems, skip_dupes, levels, excl_ids, struct_ids)
            total_copied += stats["copied"]
            total_skipped += stats["skipped"]
            total_fail += stats["fail"]
            seg = u"→ %s：复制 %d 个" % (safe_name(tgt), stats["copied"])
            if stats["skipped"]:
                seg += u"，跳过重复 %d 个" % stats["skipped"]
            if stats["fail"]:
                seg += u"，失败 %d 个" % stats["fail"]
            if stats["z_warn"]:
                seg += u"，位置异常 %d 个" % stats["z_warn"]
            if stats["unmapped"]:
                seg += u"，标高未匹配 %d 处" % stats["unmapped"]
            lines.append(seg)
            for item in stats["failures"][:3]:
                lines.append(u"    失败：%s" % item)
            if stats["new_ids"]:
                last_ids = stats["new_ids"]
        tx.Commit()
    except Exception:
        try:
            tx.RollBack()
        except Exception:
            pass
        log_line(traceback.format_exc())
        return u"楼层结构复制失败，已回滚：\n%s" % traceback.format_exc().splitlines()[-1], []

    if last_ids:
        try:
            uidoc.Selection.SetElementIds(DotNetList[ElementId](last_ids))
        except Exception:
            pass
    lines.append(u"合计：复制 %d 个，跳过 %d 个，失败 %d 个。可 Ctrl+Z 整体撤销。" % (
        total_copied, total_skipped, total_fail))
    log_line(u"；".join(lines))
    return u"\n".join(lines), last_ids


SHELL_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="楼层结构复制" Height="640" Width="720" MinWidth="660" MinHeight="560"
        WindowStartupLocation="CenterScreen" ResizeMode="CanResize"
        Background="#FFF7FBF9">
  <Grid Margin="16">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <StackPanel Grid.Row="0" Orientation="Horizontal" Margin="0,0,0,8">
      <TextBlock Text="源楼层" VerticalAlignment="Center" Width="64" Foreground="#FF263043"/>
      <ComboBox x:Name="srcBox" Width="320" Height="28" VerticalContentAlignment="Center"/>
    </StackPanel>

    <Grid Grid.Row="1" Margin="0,4,0,4">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBlock Text="目标楼层（Ctrl / Shift 可多选）" VerticalAlignment="Center" Foreground="#FF263043"/>
      <Button x:Name="btnAll" Grid.Column="1" Content="全选" Width="64" Height="26"/>
    </Grid>

    <Border Grid.Row="2" BorderBrush="#FFBFC8D6" BorderThickness="1" CornerRadius="6">
      <ListBox x:Name="targetList" SelectionMode="Extended" Margin="2"/>
    </Border>

    <StackPanel Grid.Row="3" Orientation="Horizontal" Margin="0,10,0,0">
      <TextBlock Text="复制范围" VerticalAlignment="Center" Width="64" Foreground="#FF263043"/>
      <ComboBox x:Name="scopeBox" Width="250" Height="28" VerticalContentAlignment="Center"/>
      <CheckBox x:Name="skipBox" Content="跳过目标层已有相同构件（防重复）" IsChecked="True"
                VerticalAlignment="Center" Margin="14,0,0,0"/>
    </StackPanel>

    <TextBox x:Name="infoBox" Grid.Row="4" Height="150" Margin="0,8,0,0" IsReadOnly="True"
             TextWrapping="Wrap" VerticalScrollBarVisibility="Auto" Background="#FFFFFFFF"
             Foreground="#FF263043" BorderBrush="#FFBFC8D6"/>

    <StackPanel Grid.Row="5" Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,12,0,0">
      <Button x:Name="btnPreview" Content="预览" Width="88" Height="32" Margin="0,0,8,0"/>
      <Button x:Name="btnGo" Content="开始复制" Width="110" Height="32" FontWeight="Bold" Margin="0,0,8,0"/>
      <Button x:Name="btnClose" Content="关闭" Width="88" Height="32"/>
    </StackPanel>
  </Grid>
</Window>
"""


class CopyWindow(forms.WPFWindow):
    def __init__(self, doc, uidoc, levels, excl_ids, struct_ids):
        forms.WPFWindow.__init__(self, SHELL_XAML, literal_string=True)
        self.doc = doc
        self.uidoc = uidoc
        self.levels = levels
        self.level_objs = [lv for lv, _mm in levels]
        self.excl_ids = excl_ids
        self.struct_ids = struct_ids
        self.action = None
        self.src_level = None
        self.chosen_targets = []
        self.chosen_elems = []
        self.chosen_skip = True
        self._target_items = []
        self._ready = False

        self.src_box = self.FindName("srcBox")
        self.target_list = self.FindName("targetList")
        self.scope_box = self.FindName("scopeBox")
        self.skip_box = self.FindName("skipBox")
        self.info_box = self.FindName("infoBox")

        for lv, elev_mm in levels:
            self.src_box.Items.Add(u"%s   (%+.3f m)" % (safe_name(lv), elev_mm / 1000.0))
        for _key, label in SCOPES:
            self.scope_box.Items.Add(label)
        self.scope_box.SelectedIndex = 0

        default_idx = 0
        try:
            gen = doc.ActiveView.GenLevel
            if gen is not None:
                gid = gen.Id.IntegerValue
                for i in range(len(levels)):
                    if levels[i][0].Id.IntegerValue == gid:
                        default_idx = i
                        break
        except Exception:
            pass
        self.src_box.SelectedIndex = default_idx

        self._refresh_targets()
        self._ready = True

        self.src_box.SelectionChanged += self._on_src_changed
        self.FindName("btnAll").Click += self._on_all
        self.FindName("btnPreview").Click += self._on_preview
        self.FindName("btnGo").Click += self._on_go
        self.FindName("btnClose").Click += self._on_close
        self.info_box.Text = (u"选好源楼层和目标楼层后点【预览】看数量，再点【开始复制】。\n"
                              u"所有改动在一个事务里，Ctrl+Z 可整体撤销。")

    def _scope_key(self):
        i = self.scope_box.SelectedIndex
        if i < 0 or i >= len(SCOPES):
            return "all"
        return SCOPES[i][0]

    def _on_src_changed(self, sender, args):
        if not self._ready:
            return
        try:
            self._refresh_targets()
        except Exception:
            log_line(traceback.format_exc())

    def _refresh_targets(self):
        self._target_items = []
        self.target_list.Items.Clear()
        src_i = self.src_box.SelectedIndex
        for i in range(len(self.levels)):
            if i == src_i:
                continue
            lv, elev_mm = self.levels[i]
            label = u"%s   (%+.3f m)" % (safe_name(lv), elev_mm / 1000.0)
            self._target_items.append((label, lv))
            self.target_list.Items.Add(label)

    def _pick_src(self):
        i = self.src_box.SelectedIndex
        if i < 0 or i >= len(self.levels):
            return None
        return self.levels[i][0]

    def _pick_targets(self):
        out = []
        try:
            selected = list(self.target_list.SelectedItems)
        except Exception:
            selected = []
        for label in selected:
            for item_label, lv in self._target_items:
                if item_label == label:
                    out.append(lv)
                    break
        return out

    def _on_all(self, sender, args):
        try:
            self.target_list.SelectAll()
        except Exception:
            log_line(traceback.format_exc())

    def _on_preview(self, sender, args):
        try:
            src = self._pick_src()
            if src is None:
                forms.alert(u"请先选择源楼层。", title=u"楼层结构复制")
                return
            targets = self._pick_targets()
            elems = collect_source(self.doc, self.uidoc, src, self._scope_key(),
                                   self.excl_ids, self.struct_ids)
            lines = [u"源楼层：%s" % safe_name(src)]
            lines.append(summarize(elems))
            if not targets:
                lines.append(u"目标楼层：未选择（在列表里选一个或多个标高）")
            else:
                names = u"、".join([safe_name(t) for t in targets[:8]])
                if len(targets) > 8:
                    names += u" …共 %d 个" % len(targets)
                lines.append(u"目标楼层：%s" % names)
            if bool(self.skip_box.IsChecked):
                lines.append(u"已勾选：目标层已有相同构件时跳过。")
            self.info_box.Text = u"\n".join(lines)
        except Exception:
            log_line(traceback.format_exc())
            forms.alert(u"预览失败：\n%s" % traceback.format_exc().splitlines()[-1], title=u"楼层结构复制")

    def _on_go(self, sender, args):
        try:
            src = self._pick_src()
            if src is None:
                forms.alert(u"请先选择源楼层。", title=u"楼层结构复制")
                return
            targets = self._pick_targets()
            if not targets:
                forms.alert(u"请先在列表里选中目标楼层（可多选）。", title=u"楼层结构复制")
                return
            elems = collect_source(self.doc, self.uidoc, src, self._scope_key(),
                                   self.excl_ids, self.struct_ids)
            if not elems:
                forms.alert(u"源楼层没有可复制的模型构件。", title=u"楼层结构复制")
                return
            self.action = "done"
            self.src_level = src
            self.chosen_targets = targets
            self.chosen_elems = elems
            self.chosen_skip = bool(self.skip_box.IsChecked)
            self.Close()
        except Exception:
            log_line(traceback.format_exc())
            forms.alert(u"出错：\n%s" % traceback.format_exc().splitlines()[-1], title=u"楼层结构复制")

    def _on_close(self, sender, args):
        self.action = None
        self.Close()


def main():
    doc = active_doc()
    if doc is None:
        forms.alert(u"请先打开一个项目。", title=u"楼层结构复制")
        return
    uidoc = revit.uidoc
    rows = all_levels(doc)
    if len(rows) < 2:
        forms.alert(u"项目里至少要有两个标高才能复制楼层。", title=u"楼层结构复制")
        return
    excl_ids = cat_id_set(EXCLUDE_NAMES)
    struct_ids = cat_id_set(STRUCT_NAMES)
    window = CopyWindow(doc, uidoc, rows, excl_ids, struct_ids)
    window.ShowDialog()
    if window.action != "done":
        log_line(u"cancel")
        return
    try:
        text, ids = run_copy(doc, uidoc, window.src_level, window.chosen_targets,
                             window.chosen_elems, window.chosen_skip,
                             window.level_objs, excl_ids, struct_ids)
    except Exception:
        log_line(traceback.format_exc())
        text = u"楼层结构复制出错：\n%s" % traceback.format_exc().splitlines()[-1]
        ids = []
    try:
        output.print_md(u"```\n%s\n```" % text)
    except Exception:
        pass
    forms.alert(text, title=u"楼层结构复制")


try:
    main()
except Exception:
    _tb = traceback.format_exc()
    try:
        log_line(_tb)
    except Exception:
        pass
    try:
        output.print_md(u"```\n%s\n```" % _tb)
    except Exception:
        pass
    try:
        forms.alert(u"楼层结构复制出错：\n%s" % _tb.splitlines()[-1], title=u"楼层结构复制")
    except Exception:
        pass
