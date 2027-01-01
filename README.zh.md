# scanbook-ocr-index

[English README](README.md) | 中文说明

把扫描版 PDF 与 EPUB 电子书整理成**本地、可按页定位**的文本检索库。

## 解决什么问题

很多扫描书 PDF 只有页面图片，没有文字层。

- 直接让视觉模型或 AI Agent「看图读书」，一页图通常要消耗上千 token，而且每次重看都要再烧一遍。
- 先用 OCR 或文字层抽取把每页转成纯文本后，用 `find` 检索只返回命中行和页码锚点（`[[pN]]`）。一次查找往往只要几十 token；已 OCR 过的页也不用重跑。
- 对 EPUB 或本身带文字层的 PDF，`extract` 可以完全跳过 OCR，直接零成本抽取文本。

全程在本地运行：页面图像、书名、搜索词都不会上传到任何服务，也不需要任何 API key。OCR 使用本地 `rapidocr-onnxruntime` 模型。

## 依赖与安装

- Python 3.10 及以上。
- `pymupdf`：打开/渲染 PDF、抽取 PDF 文字层。
- `rapidocr-onnxruntime`：本地 OCR（会自动带入 `onnxruntime` CPU 版、`numpy`、`Pillow`、OpenCV 等依赖）。

完整安装（推荐，装完 6 个子命令全部开箱可跑）：

```bash
python -m pip install -r requirements.txt
```

`requirements.txt` 内容为：

```text
pymupdf>=1.24
rapidocr-onnxruntime>=1.3
```

只做纯文本处理的用户：如果只用 `scan`、`extract`（处理 EPUB 或带文字层的 PDF）、`find`、`stat`，可以只装 `pymupdf`（`pip install "pymupdf>=1.24"`），不装 `rapidocr-onnxruntime`。代码对 RapidOCR 是**延迟导入**，这几个子命令不会触发 import。若要在这种纯文本环境里跑测试套件，另装 `pillow` 用于生成测试图片即可（OCR 测试会自动跳过）。

### OCR 显卡加速：DirectML（可选）与 `--no-dml`

- 默认情况下，`ocr` 和 `ocrall` 会检查 `onnxruntime` 可用的 providers：如果有 `DmlExecutionProvider`，就尝试 `RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)`（Windows 下走 DirectX 12，无需 CUDA/cuDNN）；若 DirectML 不存在或初始化失败，自动回退 CPU。
- `requirements.txt` **不包含** `onnxruntime-directml`。想用 DirectML 显卡加速时，避免同时混装两个 onnxruntime 包（先卸 CPU 版再装 DirectML 版）：

  ```bash
  python -m pip uninstall -y onnxruntime onnxruntime-directml
  python -m pip install onnxruntime-directml
  ```

- 加 `--no-dml`（`ocr` / `ocrall` 均支持）可强制走 CPU，并完全跳过 DirectML 探测，避免无 DirectML 机器刷一堆 provider 警告。
- `--threads N` 会在加载 OCR 引擎前设置环境变量 `OMP_NUM_THREADS` 和 `ORT_NUM_THREADS`。若在同一 Python 进程里事先已 import 过 `rapidocr_onnxruntime`，后设环境变量对线程池的影响可能有限；本工具的 CLI 每次独立进程运行，能正常生效。

## 书库目录怎么指定

所有命令都在一个书库根目录上工作，索引统一写到 **`<books-dir>/_index/`**（ASCII 目录名，对 Linux/Windows 跨平台路径都友好）。

优先级从高到低：

1. `--books-dir DIR`（也支持 `--books-dir=DIR`）。**放在子命令前或后都可以**：
   ```bash
   python scanbook.py --books-dir ./my_books scan
   python scanbook.py scan --books-dir ./my_books
   ```
   若多次传入 `--books-dir`，以最后一次为准。
2. 环境变量 `SCANBOOK_BOOKS_DIR`。
3. 默认 `./books`（相对于当前工作目录）。

示例：

```bash
export SCANBOOK_BOOKS_DIR=/path/to/my_books
python scanbook.py scan
python scanbook.py find "4826"
```

Windows PowerShell 设置环境变量写法：`$env:SCANBOOK_BOOKS_DIR = ".\my_books"`。

## 6 个子命令与参数表

把 PDF/EPUB 放进书库目录（支持子文件夹递归搜索，`_index/` 自身会被排除）。

| 子命令 | 位置参数 | 选项 | 作用 |
|---|---|---|---|
| `scan` | — | — | 遍历 `*.pdf` / `*.epub`，统计页数、体积、是否有文字层，保留并对账 OCR 进度，写出 `_index/manifest.json`。 |
| `extract` | `book` | — | 不用 OCR，直接抽取 EPUB 章节文本或 PDF 文字层。 |
| `ocr` | `book` | `--pages SPEC`（默认全部）、`--scale FLOAT`（默认 `2.0`）、`--force`、`--threads N`、`--no-dml` | 按页渲染并 OCR PDF，支持按页断点续跑。 |
| `ocrall` | — | `--scale FLOAT`（默认 `2.0`）、`--threads N`、`--no-dml` | 找出还没 OCR 完的扫描版 PDF，逐本接着跑。 |
| `find` | `keyword` | `--book SUBSTR`、`--limit N`（默认 `40`） | 在 `_index/*.txt` 中逐行搜索关键词并输出页码。 |
| `stat` | — | — | 输出书库本数与总页数、OCR 完成页数与百分比、粗估省下的 token、`.txt` 索引体积。 |

`book` 可以是文件名（自动在书库目录下递归查找）、相对书库目录的路径、相对当前工作目录的路径或绝对路径。找不到书或参数非法时返回非零退出码（用户输入类错误返回 `2`，不再用 `assert` 抛 traceback）。

### 常用命令示例

```bash
# 1. 扫库生成总账
python scanbook.py --books-dir ./books scan

# 2. 快路径：直接抽文字层 / EPUB（零 OCR）
python scanbook.py --books-dir ./books extract mybook.epub
python scanbook.py --books-dir ./books extract text-layer-book.pdf

# 3. 扫描书 OCR：先跑 1-20 页，之后断点续跑剩余页
python scanbook.py --books-dir ./books ocr scanned.pdf --pages 1-20 --no-dml
python scanbook.py --books-dir ./books ocr scanned.pdf --no-dml

# 4. 批量 OCR 所有未完成的扫描书
python scanbook.py --books-dir ./books ocrall --threads 2 --no-dml

# 5. 检索与进度查看
python scanbook.py --books-dir ./books find "mountain"
python scanbook.py --books-dir ./books find "mountain" --book mybook --limit 10
python scanbook.py --books-dir ./books stat
```

### 具体行为细节（如实说明）

- **`ocr --pages` 页码范围**：从 1 开始计数。支持 `all`、`1-20`、`5` 或 `1,3,5-8` 逗号组合。区间超出总页数的部分会被截断；页码小于 1、区间倒序或非法字符串会报错并以非零退出码结束。`--scale` 是传给 `Matrix(scale, scale)` 的渲染缩放倍数。
- **`ocr` 断点续跑**：
  - 每页记录保存在 `<stem>.pages.jsonl`，以 **1-based** 的 `"page"` 字段标识页码，已完成的页自动跳过。
  - 每完成一页立即 flush 追加写入 `.pages.jsonl`，中途异常退出也不丢已完成页。
  - 每次 `ocr` 结束时（即使本次待跑页数为 0），都会把 `.pages.jsonl` 去重并按页码升序重写一遍，同时由它重新生成 `<stem>.txt` 和 `manifest.json`。因此重复运行不会重复记页，也能补回缺失的 `.txt`。
  - `--force` 会丢弃该书此前保存的全部 OCR 记录，从空的 `.pages.jsonl` 重建（若同时指定 `--pages`，新索引里就只含这批页）。
  - 只有确实存在待跑页时才会初始化 OCR 引擎。
- **`extract` 的页码锚点**：
  - PDF：`[[pN]]` 是真实的 1-based PDF 页码。无文字的空页被跳过，页码不会前移（例如第 1、3 页有字，标记就是 `[[p1]]` 和 `[[p3]]`）。
  - EPUB：若存在且能解析 `META-INF/container.xml` 和 OPF 文件，按 **OPF `<spine>` 阅读顺序**抽取章节；否则回退为 **HTML/XHTML 文件名字典序**。此时 `[[pN]]` 是抽取到的非空章节段的顺序号（不是纸书印刷页码）。抽取时会去掉 `<script>`/`<style>`、把标签转为换行、解码 `&amp;`/`&nbsp;` 等 HTML 实体并合并空行。
  - `extract` 和 `ocr` 写的是同一个 `<stem>.txt`，后执行者覆盖其内容。
- **`ocrall` 的选书条件**：前 20 页抽样中文字层页数为 **0**，且已完成 OCR 页数（优先按 `.pages.jsonl` 统计，回退看 `manifest.json`）小于总页数。若一本书前 20 页里混有少量文字页，`ocrall` 会跳过它，请对这种书直接显式调用 `ocr`。
- **`find` 匹配规则**：逐行做**区分大小写的字面子串匹配**（非正则）。输出形如：
  ```text
  mybook p2: beta mountain 2002
  ```
  末尾再打印一行汇总，如 `1 match(es)`；达到 `--limit` 上限时打印 `... (stopped at --limit N)`。`--book SUBSTR` 只搜 `<stem>` 包含该子串的书。空索引搜不到东西时输出 `0 match(es)` 且退出码为 0。

## 索引文件结构与格式

```text
<books-dir>/
  _index/
    manifest.json
    <stem>.txt            # 带页码锚点的全文
    <stem>.pages.jsonl    # 每个 OCR 页一条 JSON（按页码排序、无重复）
  mybook.pdf
  mybook.epub
```

`<stem>` 指源文件主文件名（`Path.stem`，例如 `mybook.pdf` 对应 `mybook`）。

### `<stem>.txt` 页码锚点格式

```text

[[p1]]
第 1 页 OCR 或抽取出的文本……

[[p2]]
第 2 页 OCR 或抽取出的文本……
```

锚点独占一行，格式为 `[[p<页码或章节序号>]]`。`find` 向下扫描时记录最近遇到的锚点作为当前页码。

### `<stem>.pages.jsonl` 格式

每行一个 JSON 对象：

```json
{"page": 1, "chars": 10, "text": "RIVER 4826"}
```

### `manifest.json` 字段表

顶层是一个 JSON 对象，键为 `key`（文件主文件名 `<stem>`），值为该书的一条记录：

| 字段 | 类型 | 含义 |
|---|---|---|
| `file` | string | 相对书库目录的源文件路径（用 `/` 分隔）；若 `ocr`/`extract` 直接指定了书库外的绝对路径，则为绝对路径字符串。 |
| `size_mb` | float | 文件体积，单位 MiB（字节数除以 `1048576`），保留 2 位小数。 |
| `pages` | int 或 null | PDF 总页数；EPUB 为 `null`。 |
| `has_text_layer` | bool | `scan` 写入：PDF 前 20 页抽样中只要有 1 页含非空文字即为 `true`；EPUB 固定为 `true`。单独跑 `extract` 不写此字段。 |
| `text_pages_sampled` | int 或 null | `scan` 写入：抽样的前 20 个 PDF 页里有文字层的页数（EPUB 为 `null`）。 |
| `ocr_pages` | int | 已完成 OCR 的页数（默认 `0`）。 |
| `ocr_chars` | int | OCR 文本总字符数（默认 `0`）。 |
| `extract_pages` | int | 跑过 `extract` 后写入：抽到的非空 PDF 页数或 EPUB 章节段数。 |
| `extract_chars` | int | 跑过 `extract` 后写入：抽出的文本总字符数。 |

## Python 调用方式

除了命令行调用，也可以在 Python 里 import 本模块。import 本身不读写文件、不加载 OCR 模型。`main(argv)` 返回整数退出码而不调用 `sys.exit`（只有 `__main__` 入口才退出进程）：

```python
import scanbook

rc = scanbook.main(["scan", "--books-dir", "./my_books"])
rc = scanbook.main(["--books-dir", "./my_books", "find", "mountain", "--limit", "5"])
```

也可以按 `build_parser()` 中定义的字段构造 `argparse.Namespace`（并确保带有 `books_dir=Path(...).resolve()`），直接调用 `cmd_scan`、`cmd_extract`、`cmd_ocr`、`cmd_ocrall`、`cmd_find`、`cmd_stat`。

## 已知限制

- **索引以文件主文件名（stem）为键**：不同子目录下的 `book.pdf`、或同目录的 `book.pdf` 与 `book.epub` 共用同一个 `<stem>`，会互相覆盖 `<stem>.txt` 和 `<stem>.pages.jsonl`。同一书库内请保持主文件名唯一。
- **只抽样前 20 页**：`has_text_layer` 与 `ocrall` 只检查前 20 页。如果一本 PDF 前面有 20 页以上纯图片封面/扉页、后面才有文字层，会被判成扫描书。
- **`scan` 只做非破坏性合并**：删了源书文件，`scan` 不会自动删除 `manifest.json` 里的旧记录或已生成的 `.txt`。
- **OCR 识别率**：取决于扫描清晰度和字体。RapidOCR 自带模型对部分相近字形会混淆（实测某粗体下 `BOOK` 会被识别为 `BO0K`，而数字串 `4826`、`7391` 精确识别），检索时优先用有辨识度的数字或短语更稳妥。OCR 主要面向印刷体，复杂竖排版、公式和手写体识别效果有限。

## 运行测试

```bash
python -B -m unittest discover -s tests -v
```

测试基于 Python 标准库 `unittest`，共 9 个用例（用 PyMuPDF 和 Pillow 现场生成测试 PDF/EPUB/图片，不依赖外部真实书籍）：

- **7 个非 OCR 测试永不跳过**：文字层 `extract` + `find` 页码命中、EPUB spine 顺序与无 container 时文件名字典序回退、`scan` + `stat` + `has_text_layer` 真假标记、`--books-dir` 前置/后置/`=` 写法与环境变量 `SCANBOOK_BOOKS_DIR` 及默认 `./books` 优先级、找不到书与非法 `--pages` 非零退出码、仓库卫生检查（无 BOM、0 个 CR 字节、无 `__pycache__`/`.pyc`、无禁用词）。
- **2 个真 RapidOCR 端到端测试**用 `@unittest.skipUnless(importlib.util.find_spec("rapidocr_onnxruntime"), "rapidocr_onnxruntime not installed")` 装饰：只在未安装 `rapidocr-onnxruntime` 时跳过这 2 个。安装后（默认 `pip install -r requirements.txt` 即满足）真实跑 CPU OCR（传 `--no-dml`，不做 mock）：
  - 生成 `RIVER 4826` 与 `BOOK 7391` 两页纯图 PDF 并断言 PDF 无文字层；先 `ocr ... --pages 1-1` 只跑第 1 页，再完整 `ocr` 断点续跑，断言 `.pages.jsonl` 恰好 2 条页记录不重复、`manifest.json` 中 `ocr_pages == 2`。
  - 跑 `find 4826` 断言只命中 `p1` 不含 `p2`；跑 `find 7391` 断言只命中 `p2` 不含 `p1`。
  - 建两本 1 页无文字层 PDF 和一本有文字层 PDF，跑 `ocrall --threads 2 --no-dml`，断言两本扫描书都产出索引且识别出对应关键词、文字层 PDF 被跳过；再跑一次 `ocrall` 确认没有待跑任务。

每个测试都在自己的 `tempfile.TemporaryDirectory()` 里建独立书库，用子进程（`-B` 加 `PYTHONDONTWRITEBYTECODE=1`）调用 CLI，测完先关闭 PDF 句柄再清理临时目录，绝不触碰任何已有书库。

## CI 位置说明

GitHub Actions 工作流文件放在 **`ci/test.yml`**，刻意不放进 `.github/workflows/`——这样不带 `workflow` scope 的 token 也能正常提交推送。

要在 GitHub 上启用 CI，把它复制到标准位置即可：

```bash
mkdir -p .github/workflows
cp ci/test.yml .github/workflows/test.yml
```

该工作流跑在 `ubuntu-latest`，矩阵包含 Python `3.10` 和 `3.12`，安装 `pymupdf rapidocr-onnxruntime pillow` 后执行 `python -B -m unittest discover -s tests`。在 Linux CI 上 RapidOCR 会真实跑 CPU 推理（字体依次回退 DejaVu / Liberation / Pillow 默认字体），因此 2 个 OCR 测试同样会实跑而不是跳过。

## 版权与合规声明

本工具仅供处理你本人合法持有或已获授权的文档。本工具不提供、也不用于绕过 DRM 加密、付费墙、登录验证或任何其他访问控制功能。请遵守所在地版权法律及所藏书籍/出版方的许可条款。所用第三方 OCR 模型与运行时库各自遵循其上游开源许可证。

## License

MIT License，Copyright (c) 2027 kimfirefly。详见 [LICENSE](LICENSE)。
