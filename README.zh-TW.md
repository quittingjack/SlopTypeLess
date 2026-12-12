<div align="center">

# SlopTypeLess

**主打簡陋實用、零廢話的 Windows 背景語音口述輸入工具**

[English](README.md) | **繁體中文**

</div>

---

SlopTypeLess 是一款主打**簡陋實用、零廢話**的 Windows 背景常駐語音轉文字工具。直接串接 **Google Gemini API**（預設 `gemini-transcribe-1`）進行高精準度語音轉錄與繁體中文（台灣慣用語）順稿，並依據游標焦點自動分流直接貼上或彈出置頂懸浮視窗。

## 核心特色

* **按一下開始、再按一下結束錄音（Toggle 模式）**：
  * 預設熱鍵為 **右側 `Alt`（`Right Alt`）**，底層透過 Windows `WH_KEYBOARD_LL` 完整攔截按下與放開訊號，**絕不觸發視窗頂部選單列**、不讓原本的輸入框失焦，並自動過濾長按重複訊號與小於 `0.4` 秒的誤觸。
  * 若偏好「按住錄音、放開結束（Push-to-Talk）」，也可於主視窗或設定檔將 `trigger_mode` 改為 `"hold"`。
* **不搶焦點的精簡懸浮膠囊 Overlay**：
  * 錄音時預設於螢幕下方工作列上方浮出極簡膠囊（可切換為畫面上方 `top`），內建即時 10 段語音波形、取消（`×`）與完成（`✓`）按鈕。
  * 採用 `WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW` 樣式，顯示或點擊膠囊皆不會搶走原本輸入框的鍵盤焦點。
* **智慧輸出分流（情境 A / 情境 B）**：
  * **情境 A（可輸入文字的區塊）**：透過 Windows UI Automation、Win32 Caret 與延遲剪貼簿探測，支援瀏覽器、LINE、Discord、Slack、Word、VS Code、終端機與部分遊戲引擎輸入框，直接自動貼上轉錄結果，並**完整還原原本的剪貼簿內容**（含文字、圖片、檔案），且不汙染 Windows `Win+V` 剪貼簿歷史紀錄與雲端剪貼簿。
  * **情境 B（桌面、純瀏覽網頁或遊戲中）**：自動彈出置頂（Always on Top）可編輯懸浮視窗，按 `Enter`（或點擊「複製」）立即複製並關閉（`Shift+Enter` 可換行微調），按 `Esc`（或點擊「關閉」）直接關閉且不更動剪貼簿。
* **智慧轉錄與中英夾雜支援**：
  * 預設使用 `gemini-transcribe-1` 的 Smart 模式（`mode: "smart"`），自動過濾口語贅字、修正口誤、補上自然標點，並可透過自訂字典強化英文專有名詞與技術術語辨識。
  * 支援自訂 `language_codes`（預設 `["zh-TW", "en-US"]`），也可切換為一般多模態 Gemini 模型（如 `gemini-2.5-flash`、`gemini-3.5-flash`）搭配自訂繁中順稿 System Prompt。
* **深色本機主視窗與系統匣常駐**：
  * **首頁總覽**：一眼檢視快捷鍵與觸發模式（`點擊切換` / `按住說話`）、**選擇麥克風裝置並即時測試收音音量條**、填入 API Key 與模型並**一鍵測試 Gemini API 連線狀態與延遲**。
  * **本機使用統計**：自動累計總錄音時間、累計輸出字數、平均每分鐘字數（CPM）、估計節省打字時間與轉錄次數（純本機儲存於 `%APPDATA%\SlopTypeLess\history.json`）。
  * **歷史紀錄 & 自訂字典 & 進階設定**：一鍵複製過往轉錄結果、管理專有名詞自訂詞彙、在介面內直接切換熱鍵與提示詞並即時生效。
  * 關閉視窗時自動縮小至右下角系統匣繼續在背景待命（藍＝待機、紅＝錄音中、琥珀＝轉錄處理中、暗紅＝錯誤），搭配柔和提示音與 Windows 系統通知，支援開機自動啟動（`--minimized`）。

---

## 快速開始（從原始碼執行）

### 1. 環境需求
* Windows 10 / 11（64-bit）
* Python 3.10 以上（建議 Python 3.13）

### 2. 安裝相依套件
```cmd
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. 設定 Gemini API Key（擇一即可）

#### 方式 A：系統環境變數（推薦）
於 PowerShell（或 Windows 系統環境變數介面）設定：
```powershell
setx GEMINI_API_KEY "你的_GEMINI_API_KEY"
```
> 設定後請重新開啟終端機或重新啟動程式以生效。

#### 方式 B：設定檔 `config.json`（或主視窗介面）
1. 啟動程式後直接於主視窗填入，或對右下角系統匣圖示點右鍵 -> **開啟設定檔 (config.json)**。
2. 在 `"gemini_api_key"` 欄位填入您的 API Key 並存檔。
3. 再次右鍵點擊系統匣圖示 -> **重新載入設定**（免重啟即刻生效）。

> **設定檔位置規則**：優先序為 `SLOPTYPELESS_CONFIG` 環境變數 -> 執行檔（或專案根目錄）旁的 `config.json`（可攜模式） -> `%APPDATA%\SlopTypeLess\config.json`。

### 4. 啟動背景常駐程式
* **無黑窗背景啟動（推薦）**：雙擊 `run.pyw`，或執行：
  ```cmd
  .venv\Scripts\pythonw.exe run.pyw
  ```
* **除錯模式（附主控台記錄）**：
  ```cmd
  .venv\Scripts\python.exe run.py --debug
  ```

---

## 打包為獨立 Windows 背景執行檔（`.exe`）

專案已內建 PyInstaller 建置腳本，產出的 `dist\SlopTypeLess.exe` 為無主控台黑窗的單一執行檔：

* **方式 1（推薦，直接雙擊或命令列執行）**：
  ```cmd
  build.bat
  ```
* **方式 2（PowerShell）**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\build.ps1
  ```

打包完成後，直接執行 `dist\SlopTypeLess.exe` 即可於系統匣常駐運作。若需開機自動啟動，直接於主視窗或系統匣右鍵選單勾選 **「開機自動啟動」** 即可。

---

## 自訂設定說明（`config.json`）

完整範例請參考 [config.example.json](config.example.json)：

| 欄位 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `gemini_api_key` | `""` | Gemini API 金鑰（留空時自動讀取 `GEMINI_API_KEY` / `GOOGLE_API_KEY` 環境變數） |
| `model` | `"gemini-transcribe-1"` | 使用的 Gemini 模型，可更換如 `"gemini-3.5-transcribe"`、`"gemini-2.5-flash"`、`"gemini-3.5-flash"` 等 |
| `api_mode` | `"auto"` | `"auto"`（自動為 `transcribe` 模型走 Interactions API、其餘走 `generateContent`）、`"interactions"` 或 `"generate_content"` |
| `hotkey` | `"right_alt"` | 觸發按鍵，支援名稱或十六進位虛擬鍵碼（見下表） |
| `trigger_mode` | `"toggle"` | `"toggle"`（按一下開始、再按一下結束）或 `"hold"`（按住錄音、放開結束） |
| `min_hold_seconds` | `0.4` | 最短有效錄音秒數，低於此值視為誤觸直接捨棄 |
| `max_record_seconds` | `180.0` | 單次最長錄音秒數（避免忘記結束） |
| `language_codes` | `["zh-TW", "en-US"]` | 語言提示（BCP-47） |
| `custom_vocabulary` | `[]` | 自訂專有名詞／術語清單（可提高特定名詞辨識率） |
| `show_status_hud` | `true` | 錄音／轉錄時是否顯示懸浮膠囊 Overlay |
| `overlay_position` | `"bottom"` | Overlay 顯示位置：`"bottom"`（畫面下方工作列上方）或 `"top"`（畫面上方） |
| `sound_feedback` | `true` | 開始／結束／錯誤時是否播放輕微提示音 |
| `paste_restore_delay_ms` | `200` | 自動貼上後等待還原原始剪貼簿的毫秒數 |
| `force_popup_window` | `false` | 設為 `true` 時一律彈出懸浮視窗（強制情境 B） |

### 常用 `hotkey` 設定值
* 修飾鍵：`right_alt`（預設）、`left_alt`、`right_ctrl`、`left_ctrl`、`right_shift`、`left_shift`
* 功能鍵：`f1` ~ `f24`、`caps_lock`、`scroll_lock`、`pause`、`insert`、`apps`、`tilde`
* 自訂虛擬鍵碼：任意 Windows Virtual-Key 十六進位碼（例如 `"0xA5"`）

修改完 `config.json` 後，只需在系統匣右鍵點選 **「重新載入設定」** 即可即時套用。

---

## 測試

```cmd
.venv\Scripts\python.exe -m pytest -v
```

---

## 隱私與安全說明

* **純本機運作、無第三方遙測**：程式僅在您觸發錄音並結束說話時，透過 HTTPS（`x-goog-api-key` Header + 系統 TLS 憑證驗證）將音訊傳送至官方 Google Gemini API（`generativelanguage.googleapis.com`），Interactions API 請求預設設定 `"store": false`。
* **錄音檔不落盤**：麥克風收音與 WAV 編碼全程於記憶體內進行，不會在硬碟留下錄音檔。
* **全域熱鍵僅比對單一按鍵**：Windows `WH_KEYBOARD_LL` 掛鉤僅檢查您設定的單一觸發熱鍵，不會記錄或回傳其他任何鍵盤輸入。
* **剪貼簿保護**：自動貼上時會標記排除 Windows `Win+V` 剪貼簿歷史紀錄與雲端同步，貼上完成後即還原原本的剪貼簿內容。
* **本機資料存放與金鑰保管**：
  * 設定檔（`config.json`）、轉錄歷史紀錄（`history.json`，最多保留 200 筆）與記錄檔（`sloptypeless.log`）預設皆存於本機 `%APPDATA%\SlopTypeLess\`（記錄檔絕不記錄 API Key 本體）。
  * 建議優先透過系統環境變數 `GEMINI_API_KEY` 提供金鑰；若將金鑰填入 `config.json`（尤其是可攜模式放在程式目錄旁），請妥善保管且**切勿將含有金鑰的 `config.json` 上傳或分享給他人**。
  * 若有隱私考量，可隨時於主視窗的「歷史紀錄」分頁點擊「清空歷史紀錄」。

---

## 授權條款

本專案採用 [MIT License](LICENSE) 釋出。
