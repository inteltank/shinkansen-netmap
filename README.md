# shinkansen-netmap

An Agent Skill for Claude Code that measures connectivity on board the Shinkansen from a Mac, and tells you when an online meeting is feasible during the trip, with the evidence and uncertainty attached. Measuring requires macOS. The rest of this document is in Japanese.

新幹線の車内でMacから通信を測り、移動中のどの時間帯なら会議できるかを、観測の根拠と不確かさを添えて人に伝えるためのClaude Codeの Agent Skill です。

## できる事

- 乗っている間、1秒ごとのping・5秒ごとの疎通・1分ごとの速度などを裏で記録する
- 時刻表から各時刻の位置を推定し、線路の地図の上に通信の良し悪しを塗った1枚のHTMLページを作る。Claude Artifactとして共有できる
- 乗る予定の列車と時刻を入れると、15分以上続けて会議できる時間帯と、相手に伝える一文を出す
- LLM・Cosense・Slack・Claude Artifactを使う作業が止まらないかも、1分ごとに判定する

扱える線路は東海道・山陽新幹線（東京〜博多）で、時刻表に書ける駅はのぞみの停車駅だけです。ひかり・こだまにしか止まらない駅を含む乗車は扱えません。

判定はpingとHTTPの疎通から推定したもので、会議の通信そのものを測ってはいません。位置はGPSではなく時刻表からの推定です。結果は測った回線でしか成り立ちません。

## 導入

Claude Codeで、このリポジトリをmarketplaceとして足して導入します。

```
/plugin marketplace add inteltank/shinkansen-netmap
/plugin install shinkansen-netmap@shinkansen-netmap
```

cloneしたリポジトリの中でClaude Codeを開くと、`.claude/skills/` から読まれます。CodexなどのAgentは `.agents/skills/` から読めます。

必要な物: macOS、Python 3.9以上、curl。Pythonの追加のパッケージは要りません。

## 計測の通信量

すべての計測を動かすと、1時間あたり約170MBを使います。従量制の回線では、pingと疎通だけの軽い計測に切り替えられます。この場合は1時間あたり約1MBです。

計測のために、次の宛先に問い合わせます。中身は乱数かダミーの要求で、利用者の情報は送りません。

- Google（generate_204）、Cloudflare（速度測定の口と1.1.1.1）、httpbin.org（応答のストリーミングの模擬）
- 届くかの確認だけ: api.anthropic.com、claude.ai、scrapbox.io、api.openai.com、slack.com

## データの置き場

- 計測のログ: `~/.local/share/shinkansen-netmap/<便の名前>/`。環境変数 `NETMAP_DATA` で変えられる
- 地図の材料: `~/.cache/shinkansen-netmap/`。環境変数 `NETMAP_CACHE` で変えられる

計測のログには、時刻と、そこから推定できる位置が含まれます。共有する前に、載せてよいかを確かめてください。

## 出典とライセンス

このリポジトリのコードはMITライセンスです。地図の材料は利用時に取得し、リポジトリには含めません。

- 線路と駅: [国土数値情報（鉄道データ）](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2025.html) 国土交通省。2025年度版 N02-25、CC BY 4.0。生成するページに出典と加工した旨を表示します
- 陸地: [Natural Earth](https://www.naturalearthdata.com/) 1:10m land を [world-atlas](https://github.com/topojson/world-atlas) 2.0.2 から取得。public domain
- 地図の描画: [Leaflet](https://leafletjs.com/) 1.9.4。BSD 2-Clause。生成するページにCSSを埋め込み、著作権の表示を残します
- 会議の基準の目安: Google MeetとMicrosoft Teamsの公式の資料
