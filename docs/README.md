# `docs/` — 文档目录

| 文档 | 内容 |
|---|---|
| [`使用手册.md`](使用手册.md) | 主手册：安装、页面功能、采集与解码、网络与多板、常用命令、常见问题 |
| [`一键安装说明.md`](一键安装说明.md) | `board/install.sh` 的安装流程、参数与验证 |
| [`DMA环深上限-255与内核补丁.md`](DMA环深上限-255与内核补丁.md) | DMA 环深上限、内核补丁与已提供的内核镜像 |
| [`img/README.md`](img/README.md) | 手册截图清单 |

其他入口：

- 仓库根 [`../README.md`](../README.md)：快速上手与目录结构
- 手动部署步骤见 [`../release/DEPLOY.md`](../DEPLOY.md)（发布包中为根目录 `DEPLOY.md`）

## 文档校验

在仓库根运行：

```powershell
python dev\check_doc.py             # 编码、表格、链接检查
python dev\audit_manual_paths.py    # 手册中的路径检查
```

生成 HTML（需要 pandoc，可选）：

```powershell
pandoc docs\使用手册.md -o 使用手册.html --toc
```
