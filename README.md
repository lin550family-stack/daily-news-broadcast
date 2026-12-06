# 每日雙語新聞語音播報播放器 · Daily Bilingual News Broadcast

透過手機瀏覽器內建語音引擎（Web Speech API）提供每日 **台灣 10 大頭條** 與 **國際 10 大頭條** 的中英文交錯語音播報，無需下載大型音檔，點開連結即可在手機背景或鎖定畫面維持常亮聆聽。

## 線上播放器網址

- **一般瀏覽器**：<https://lin550family-stack.github.io/daily-news-broadcast/>
- **LINE 推播專用（強制外部瀏覽器開啟）**：<https://lin550family-stack.github.io/daily-news-broadcast/?openExternalBrowser=1>

> **提示**：由於 LINE App 內建瀏覽器對語音合成（`speechSynthesis`）有限制，透過 LINE 推播分享連結時請務必加上 `?openExternalBrowser=1`，系統會自動以 Safari 或 Chrome 開啟播放器。

## 主要功能

- **三種播報模式**：
  - **中英交錯（預設）**：開場白 → 台灣 1–10 逐則中文播報接英文播報 → 國際 1–10 逐則中文播報接英文播報 → 結語
  - **純中文**：僅朗讀所有中文播報段落
  - **純英文**：僅朗讀所有英文播報段落
- **新聞範圍篩選**：全部（20 則）、僅台灣頭條（10 則）、僅國際頭條（10 則）
- **單則 / 單語快速點播**：點擊任一新聞卡片的「播報此則」、「中文播報」或「English Broadcast」按鈕，即可從該段起接續播報
- **多語速與聲線設定**：支援 `0.85x`、`1.0x`、`1.15x`、`1.25x`、`1.5x` 語速，並可手動挑選 iOS / Android 內建之普通話（`zh-CN`）與美式英文語音及試聽
- **跨平台手機防護**：針對 iOS Safari 使用者手勢鎖、Android `speechSynthesis.pause()` 異常、語音分句切割、Wake Lock 螢幕常亮與網路快取自動避讓進行優化
- **歷史日期存檔切換**：可從頁首選單檢視與回聽過去發布的新聞期數

## 資料結構與更新腳本

每日新聞存放於 `data/` 目錄下：

- `data/latest.json`：最新一期完整新聞資料
- `data/YYYY-MM-DD.json`：依台北時間日期存檔的各期資料
- `data/index.json`：存檔日期索引（依日期新至舊排序，最多保留 90 天）

### `version: 1` JSON Schema

```json
{
  "version": 1,
  "date": "2026-12-06",
  "timezone": "Asia/Taipei",
  "generated_at": "2026-12-06T06:32:00+08:00",
  "weekday_zh": "星期日",
  "weekday_en": "Sunday",
  "opening": { "zh": "...", "en": "..." },
  "taiwan": [
    {
      "id": "tw-1",
      "number": 1,
      "title_zh": "...",
      "title_en": "...",
      "zh": "...",
      "en": "...",
      "source": "中央社 CNA"
    }
  ],
  "international": [
    {
      "id": "intl-1",
      "number": 1,
      "title_zh": "...",
      "title_en": "...",
      "zh": "...",
      "en": "...",
      "source": "Reuters / 中央社"
    }
  ],
  "closing": { "zh": "...", "en": "..." }
}
```

### 更新指令

```bash
python3 scripts/update_broadcast.py path/to/today.json
# 僅驗證格式不寫入：
python3 scripts/update_broadcast.py --validate data/latest.json
```

## 每日自動化流程

1. 每日 **06:30（Asia/Taipei）** 自動彙整過去 24 小時台灣 10 大頭條與國際 10 大頭條雙語新聞稿。
2. 執行 `scripts/update_broadcast.py` 驗證並寫入 `data/` 後推送至本儲存庫 `gh-pages` 分支，自動觸發 GitHub Pages 更新。
3. 於 **06:35（Asia/Taipei）** 發送 LINE 晨間推播，並於訊息頂部附上可直接在外部瀏覽器播放的網址 `?openExternalBrowser=1`。
