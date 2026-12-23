# nextgen / sfcloc

通用、遊戲無關的 SFC 繁體中文化自動化引擎（Python ≥ 3.11，零執行期依賴）。
設計文件：[docs/nextgen](../docs/nextgen/README.md)。

```text
nextgen/
  sfcloc/            引擎（rom, text, font, translate, qa, patch, adapters, pipeline）
  games/_template/   新遊戲範本（game.toml、碼表、術語表）
  agents/            AI 代理工作契約（翻譯、逆向、QA 審查）
  configs/           外部工具環境變數與預期版本
  workflows/         需外部二進位的 CI 範本（模擬器 QA）
  tests/             pytest；含合成 ROM 端對端測試
```

## 快速開始

```bash
cd nextgen
pip install -e ".[dev]"        # 或直接 python -m pytest（pythonpath 已設定）
python -m pytest -q

python -m sfcloc stages
cp -r games/_template games/my-game      # 編輯 game.toml、encoding/ja.tbl
python -m sfcloc run games/my-game --rom /path/to/original.sfc
#   -> 停在 translate waiting，workspace/text/batches/*.json 交給 AI 代理
#   -> 代理寫出 games/my-game/text/translations.json（{id: 繁中}）
python -m sfcloc run games/my-game --rom /path/to/original.sfc
```

## 規則

- 原版 ROM 只讀；所有產物在 games/<id>/workspace/（已 .gitignore）。
- 不提交 ROM、抽出的日文原文、補丁。
- 階段未過閘門不得為 done；skipped / waiting / not_implemented 不算完成。
- 通用引擎中不得出現任何特定遊戲位址。

## 證據式文字候選掃描

新增 sfcloc.text.candidate_scan，可依據已知字表、結束碼、控制碼參數及雙位元組前綴，
產生只讀的文字候選清單、連續訊息區段、ROM SHA-256 與拒絕原因統計。
所有結果均標記 candidate_only；必須用 Mesen/Snes9x 讀取中斷點或追蹤紀錄確認後，
才能升級為遊戲專用文字區。使用方式與證據限制見 docs/TEXT_CANDIDATE_SCAN.md。

## 通用點陣字型 Renderer

新增 sfcloc.font.renderer，支援 8x8／16x16 單色字形、SNES 1／2／4bpp 平面編碼、
可設定 16x16 四象限 tile 順序、TTC/OTF/TTF Unicode cmap 覆蓋檢查，
以及 bitmap → ROM tile bytes → bitmap 的無損回讀驗證。詳見 docs/FONT_RENDERER.md。
字型檔渲染需安裝可選依賴：pip install -e ".[font]"。

## 無指標表的跳轉式文字搬移

新增 build_escape_rom，可讓遊戲專用 Adapter 提供已驗證的 inline escape stub，
把超長訊息移到安全擴充空間，而不修改原本的指標表。通用引擎不預設任何 opcode；
搬移前會檢查自由空間、bank 邊界、原訊息槽位與 stub 長度，失敗時不寫入任何位元組。
詳見 docs/ESCAPE_RELOCATION.md。

## ROM 保護範圍與 Staff Roll 安全閘門

可在遊戲設定中宣告以 headerless ROM 檔案位址表示的保護區，並要求至少有一段
已核實的 Staff Roll 範圍。QA 會逐位元組比較原版與候選 ROM；未核實、越界或被修改的
保護區會阻擋 QA 與 BPS 發布。設定方式見 docs/PROTECTED_RANGES.md。

## 控制碼參數與雙位元組字碼安全擷取

可在遊戲設定的 `[encoding]` 區塊聲明 token 後續位元組數：

```toml
[encoding]
table = "encoding/ja.tbl"

[encoding.command_args]
"0x05" = 1

[encoding.prefix_args]
"0x01" = 1
```

`command_args` 表示單 byte 控制碼後面有幾個參數 byte；
`prefix_args` 表示雙位元組／多位元組字碼前綴後面有幾個尾碼 byte。
例如 `05=<NAME>` 且 `command_args["0x05"] = 1` 時，`05 00`
會以單一 token `<NAME:00>` 解碼、回寫，不會把參數內的 `00`
誤當成訊息終止符。未登錄的多位元組字碼會保留為 `<$0100>`。

舊專案可暫時沿用 `[text_scan]` 中的設定；若 `[encoding]` 和
`[text_scan]` 同時設定，兩者必須完全一致。終止符的第一個 byte
不可同時是命令或字碼前綴，且終止符不得與字表中的多位元組 token 形成前綴重疊。這些設定只宣告長度，不會自動證明控制碼意義、
字碼安全或遊戲執行期行為；每款遊戲仍須以 ROM 與追蹤證據確認。

詳見 [Parameter-aware text tokens](docs/PARAMETER_AWARE_TEXT.md)。

## Pipeline 文字候選掃描

第三階段 locate_text 可透過遊戲設定中的 `[text_scan]` 呼叫證據式文字掃描器，
並產生 `analysis/text_candidates.json`。掃描結果仍為 `candidate_only`，階段狀態為
`waiting`，必須經 Mesen/Snes9x 讀取中斷點或追蹤證據確認後，才能建立正式的
`text_regions`。設定與使用方式見 docs/TEXT_CANDIDATE_PIPELINE.md。
