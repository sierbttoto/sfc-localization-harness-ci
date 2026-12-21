# Ruin Arm：Google Drive 私有 ROM 存取設定

這份文件說明如何讓公開 CI runner 只透過 GitHub Actions OIDC，讀取使用者 Google Drive 中的兩份私有 ROM。

## 已更新的工作流程

- `.github/workflows/ruin-arm-worldmap-runtime-qa.yml`
  - 使用 `google-github-actions/auth@v3` 以 GitHub OIDC 取得短效 Google access token。
  - 只要求 `https://www.googleapis.com/auth/drive.readonly`。
  - 從指定資料夾尋找兩份 ROM，下載後立即核對檔案大小與 SHA-256。
  - ROM 不會寫回 GitHub repo 或 QA evidence branch。
- `.github/workflows/ruin-arm-secrets-preflight.yml`
  - 改為檢查 Google Drive OIDC Actions Variables。
  - 保留既有私人 Harness token 權限檢查與 runtime workflow dispatch。

## 一、Google Cloud 設定

使用你自己的 Google Cloud 專案（可沿用既有專案）。

1. 在 Google Cloud Console 啟用 Google Drive API 與 IAM Service Account Credentials API。
2. 建立專用服務帳戶，例如 `ruin-arm-drive-readonly`。
3. 不要建立或下載服務帳戶 JSON key。
4. 建立 Workload Identity Pool，並在其中建立 OIDC Provider：
   - Issuer URL：`https://token.actions.githubusercontent.com`
   - Attribute mappings：

```
google.subject=assertion.sub
attribute.repository=assertion.repository
attribute.ref=assertion.ref
attribute.event_name=assertion.event_name
attribute.workflow_ref=assertion.workflow_ref
```

   - Attribute condition（只允許指定 repo、main 分支與這個手動觸發的 QA workflow）：

```
assertion.repository == 'sierbttoto/sfc-localization-harness-ci' &&
assertion.ref == 'refs/heads/main' &&
(assertion.event_name == 'push' || assertion.event_name == 'workflow_dispatch') &&
assertion.workflow_ref == 'sierbttoto/sfc-localization-harness-ci/.github/workflows/ruin-arm-worldmap-runtime-qa.yml@refs/heads/main'
```

5. 在服務帳戶的 IAM 權限中，授予該 Workload Identity Pool 的指定 repository principal `roles/iam.workloadIdentityUser`。使用以下 principalSet 格式，並替換專案編號與 pool ID：

```
principalSet://iam.googleapis.com/projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/attribute.repository/sierbttoto/sfc-localization-harness-ci
```

6. 請勿授予整個 Google Cloud 專案的廣泛權限。Drive 資料權限由下一節的資料夾分享控制。

## 二、只分享 QA 資料夾

在 Google Drive 開啟存放 ROM 的資料夾，將專用服務帳戶的電子郵件地址加入分享對象，權限設為「檢視者」。

- 資料夾維持「受限制」。
- 不要設定「知道連結的任何人」。
- 不要分享整個雲端硬碟。
- 兩份 ROM 必須是指定資料夾的直接子檔案。

## 三、GitHub Actions Variables

到：

`https://github.com/sierbttoto/sfc-localization-harness-ci/settings/variables/actions`

新增三個 Repository Variables（不是 Secrets）：

| Name | Value |
| --- | --- |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/providers/PROVIDER_ID` |
| `GCP_SERVICE_ACCOUNT_EMAIL` | 專用服務帳戶完整電子郵件地址 |
| `GDRIVE_FOLDER_ID` | 目標 Google Drive 資料夾 ID |

既有 `PRIVATE_REPO_WRITE_TOKEN` Secret 必須保留，因為 workflow 仍需把 QA 截圖與報告推送到私人 Harness。

## 四、ROM 檔名與身分

工作流程接受以下檔名（每一類必須恰好有一個）：

| 類型 | 接受的檔名 | 大小 | SHA-256 |
| --- | --- | ---: | --- |
| 日版原始 ROM | `ruin-arm-base-jp.sfc` 或 `Ruin Arm (Japan).sfc` | 2,621,440 bytes | `5539832423c97a2a1be2d3e47403ca73a1d34c477d2b169508ce92a239eaf364` |
| 整合候選 ROM | `ruin-arm-combined-candidate.sfc` 或 `Ruin_Arm_NameEntry_and_WorldMap_Combined_test_not_emulator_verified.sfc` | 4,194,304 bytes | `8e09cd827a19c7b8dccdbd41adeda3b8ef3213acf26c98a40e1fefa0694e3c92` |

工作流程會先列舉資料夾直接子檔案，再使用 Drive API 的 `files.get?alt=media` 下載二進位檔，最後核對大小與 SHA-256。任何一項不符都會停止，不會繼續執行遊戲 QA。

## 五、啟動驗收

完成 Google Cloud 設定、資料夾分享及三個 Actions Variables 後，更新公開 CI 的觸發檔：

`.github/dispatch-ruin-arm-runtime-qa`

這會啟動 Google Drive OIDC preflight，通過後自動 dispatch 五場景雙 ROM Snes9x QA。

## 安全與驗收界線

- 不使用公開下載連結。
- 不使用長期服務帳戶 JSON key。
- GitHub OIDC token 與 Google access token 都是短效憑證。
- 只授予指定服務帳戶對指定 Drive 資料夾的檢視權。
- ROM 下載到 GitHub runner 暫存目錄，結束時刪除。
- 不將 ROM、BPS 或 savestate 上傳到 GitHub。
- 五場景完成後仍需人工檢視 PNG/VRAM；像素差異不等於語意正確。
- Staff Roll 與日文字典保護規則維持不變。

## 現況

工作流程已切換到 Google Drive OIDC 模式；但在 Google Cloud Provider、服務帳戶、資料夾檢視權限與三個 Actions Variables 設定完成以前，不應觸發正式 runtime QA。Google Drive 連結本身不能代替服務帳戶授權。
