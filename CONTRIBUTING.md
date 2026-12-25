# 一起做按钮

六吨工具箱由桂林理工大学BIM协会维护，欢迎协会成员投稿新按钮、修 bug、补文档。

## 提需求 / 报 bug

到 [GitHub Issues](https://github.com/glut-bim/liudun-toolbox/issues) 提一条：

- 报 bug：Revit 版本、点的哪个按钮、报错截图；独立版附 `%APPDATA%\六吨工具箱\logs\host.log` 最后几行。
- 提需求：你在做什么活、现在怎么手动做、希望按钮做到哪一步。

## 投稿新按钮

一个按钮就是一个文件夹，放在 `六吨工具箱.extension/六吨工具箱.tab/<面板>.panel/` 下：

```
XX功能.pushbutton/
├── script.py     # 按钮逻辑，IronPython，文件头写清功能与用法
├── bundle.yaml   # title / tooltip / author / min_revit_version
└── icon.png      # 图标
```

规矩：

1. **只读优先**：诊断类按钮不改模型；写操作必须有确认框、单事务、能 `Ctrl+Z` 撤销。
2. **先在模型副本上测**，测过的 Revit 版本写进 `bundle.yaml` 的 `min_revit_version`，没测过的不要写。
3. `tooltip` 一句话说清这个按钮干什么，它会进 [FEATURES.md](FEATURES.md) 功能卡片。
4. 改完开 Pull Request，说明测了什么、怎么测的。维护者审核后合并并署名。

## 改文档

- 功能说明改对应按钮的 `bundle.yaml`，`FEATURES.md` 由它自动生成，不要手工编辑。
- 版本发布时同步更新 `CHANGELOG.md` 和三处 `version.json`，版本号三处必须一致。
