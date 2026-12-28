# 个人每日资产估值看板

极简、零运维、隐私优先的个人每日资产估值看板（监控 **MSTR**、**ASST**、**VOO**、**QQQM**、**BTC**）。

- 每天通过 **GitHub Actions** 在美股收盘后自动抓取收盘价与汇率（Frankfurter API）并写入 `static/prices.json`。
- 前端为纯静态单页应用（Web/PWA），支持添加到手机主屏幕。
- **隐私保护**：买入/卖出交易流水、手动持仓、平均成本（USD）及显示币种仅保存在浏览器 `localStorage`，不写入仓库。
- **买入/卖出记账与自动均价**：支持记录每笔买入、卖出及可选手续费，按时间顺序用**加权平均成本法**自动计算持有数量、加权均价、浮盈亏与已实现盈亏，并提供 JSON 导入/导出备份。
- **多币种切换**：底层统一 USD 计价，顶部支持 `USD / HKD / CNY` 一键折算显示。

## 部署到 GitHub Pages 步骤

1. **创建仓库并推送代码**
   在 GitHub 新建仓库（如 `daily-asset-dashboard`，公开或私有均可），将本项目所有文件推送至 `main` 分支。
2. **开启 GitHub Actions 写入权限**
   进入仓库 `Settings` → `Actions` → `General` → `Workflow permissions`，选择 **Read and write permissions** 并保存。
3. **手动触发首次抓取**
   进入仓库 `Actions` → 选择 `Update Daily Prices` → 点击 `Run workflow`，等待约 10 秒生成首份 `static/prices.json`。
4. **开启 GitHub Pages**
   进入仓库 `Settings` → `Pages` → `Build and deployment` 中选择 `Deploy from a branch`，分支选 `main`、目录选 `/ (root)` 并保存。
   *(注：免费版 GitHub 账号下 Pages 通常需要公开仓库；私有仓库可改用 Cloudflare Pages / Vercel 零成本托管。)*
5. **手机端添加到主屏幕**
   打开分配的 `https://<你的用户名>.github.io/<仓库名>/`：
   - iOS Safari：点击底部分享图标 → `添加到主屏幕`
   - Android Chrome：点击右上角菜单 → `添加到主屏幕` / `安装应用`
   首次打开点击「编辑持仓」填写你的数量与平均成本（USD）即可。

## 本地预览

```bash
python scripts/fetch_prices.py
python -m http.server 8000
# 浏览器打开 http://localhost:8000
```
