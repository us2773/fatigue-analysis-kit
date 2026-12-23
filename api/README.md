# 動画受信・分析API

`sample`モードでは、動画を受信・保存し、動画ストリームを確認してから
固定のサンプルJSONを返します（2.18はサンプル値）。
`real`モードを指定すると、Compose経由で実際のffspaceを順次実行します。

## 起動

サーバ運用ではリポジトリの `.env` に `FF_ANALYSIS_MODE` (`real` / `sample`)、
`DB_PURPOSE`、`DB_SCHEMA`、公開アドレスと `API_PORT` を指定し、
PowerShellで `./scripts/start-real-api.ps1` を実行します。処理はフォアグラウンドで動き、
Ctrl+C で停止します。アクセスのメソッド、ルート、HTTPステータスをログ出力します
（クエリ文字列は記録しません）。`-NoBuild` はビルドを省略、`-Config` は起動予定の設定を表示します。

DBは `data/10_measurements/<用途>/<スキーマ>/` 内に `.sqlite3`、`.sqlite`、`.db` の
ファイルをちょうど1つ置きます。sampleモードの用途は `sample`、realでは `sample` 以外を
明示します。名前には英数字、`_`、`-` を使用します。DB未配置、複数配置、不正な組み合わせ、
未対応スキーマでは起動しません。既存 `data/10_measurements/measurements_v2.sqlite3` を
利用する場合はサーバを停止してバックアップし、例えば `lab/v2/` に移して `.env` で指定します。
ファイルの移動は自動実行しません。

空のDBを明示的に新規作成する場合、APIをインストールしたPython環境で以下を実行します。
`--schema` は作成するDBの構造とディレクトリ名を指定します。対応値は `v1`、`v2` で、
現行APIが利用できるのは `v2` です。既存DBが同じディレクトリにあれば作成を拒否します。

```powershell
python -m fatigue_analysis_api.database_admin --data-dir data --purpose sample --schema v2
```

Linux等でDocker Composeを直接使う場合も `.env` とDBを準備し、realモードでは
3つのComposeファイルを指定します。

```bash
docker compose --env-file .env --project-name fatigue-analysis-kit -f compose.yaml -f compose.api.yaml -f compose.real.yaml up --build api
```

初期設定では`http://127.0.0.1:8000`から接続できます。研究室LANの別PCから使う場合は、
`.env` で`API_HOST=0.0.0.0`を設定して起動し、サーバのLANアドレスへ接続します。
認証・HTTPSを実装する前の、研究室内の疎通確認用です。

Dockerを使わない開発用の起動方法は次の通りです。ffprobeは別途インストールしてPATHへ追加してください。
環境変数 `FF_ANALYSIS_MODE`、`DB_PURPOSE`、`DB_SCHEMA`、`API_SELECTED_FEATURES_VERSION` も設定してください。

```bash
python -m venv .venv-api
# Linux/macOS: source .venv-api/bin/activate
# Windows PowerShell: .\.venv-api\Scripts\Activate.ps1
python -m pip install -e './api[test]'
export FF_ANALYSIS_MODE=sample DB_PURPOSE=sample DB_SCHEMA=v2 API_SELECTED_FEATURES_VERSION=261206_ddi
python -m uvicorn fatigue_analysis_api.app:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

最小構成では**必ず1ワーカー・1プロセス**で起動します。
処理中に別の分析依頼が来た場合はHTTP 409 / `SERVER_BUSY`を返します。キューや並列処理は後続の課題です。

## リクエスト

| API | 用途 |
| --- | --- |
| `GET /health` | 接続確認。`analysis_mode: "sample"`と、サーバーで設定したパイプラインを返す。 |
| `POST /v1/analyses` | 動画本体を送信し、レスポンスJSONを受け取る。 |

動画は**HTTPリクエスト本文にバイナリとして直接**送ります。multipartやbase64にはしません。
`Content-Type`はMP4なら`video/mp4`、MOVなら`video/quicktime`です。
現在選択できるパイプラインは`daily`だけで、追加のクエリ項目や重複指定は拒否します。
分析パラメータを変更するAPIは用意しません。

```bash
curl --fail-with-body \
  -X POST 'http://127.0.0.1:8000/v1/analyses' \
  -H 'Content-Type: video/mp4' \
  --data-binary '@sample.mp4'
```

Windows PowerShellでは`curl.exe`を使い、上記を1行で実行できます。
Tkinter側では、ファイルを開いてHTTPライブラリへ本文として渡せば同じリクエストになります。

受信した動画は`data/01_raw/movie/<analysis_id>.mp4`または`.mov`に保存します。
`analysis_id`はサーバ発行のUUIDで、レスポンスとログにも同じIDが入ります。
元のファイル名は送る必要がなく、同名ファイルの上書きやファイル名に含まれる個人情報の記録を避けられます。
既存の分析用データを誤って処理しないよう、この段階では`run.sh`を呼び出しません。

## レスポンス

正常時はHTTP 200で、既に取り決めたJSON構造を返します。

```json
{
  "schema_version": "1.0",
  "analysis_id": "サーバ発行のID",
  "status": "succeeded",
  "result": {
    "features": [
      {
        "id": "AU02_trend_mean",
        "label": "AU02 トレンド平均",
        "value": 2.18,
        "describe": null,
        "error": null
      }
    ],
    "summary": {"message": null, "advise": null}
  },
  "error": null,
  "metadata": {
    "pipeline": "daily",
    "analysis_version": "sample-v1",
    "parameter_set_id": null
  }
}
```

`X-Analysis-Mode: sample`ヘッダーと`metadata.analysis_version`でサンプル応答を識別できます。
Tkinterアプリは、正常時・失敗時ともレスポンス本文をそのまま表示してください。

エラー時も同じ外側の構造で、`status: "failed"`、`result: null`、
`error: {"code": "...", "message": "...", "stage": "...", "detail": null}`を返します。

| HTTP | 主なエラーコード | 状況 |
| --- | --- | --- |
| 400 | `INVALID_ANALYSIS_REQUEST`, `EMPTY_VIDEO`, `INVALID_CONTENT_LENGTH`, `UPLOAD_INTERRUPTED` | リクエストの不備・送信中断 |
| 409 | `SERVER_BUSY` | 別の動画を処理中 |
| 413 | `VIDEO_TOO_LARGE` | 動画容量が上限を超過 |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | 対応しないContent-Type |
| 422 | `INVALID_VIDEO`, `VIDEO_VALIDATION_TIMEOUT` | 動画ストリームの確認失敗 |
| 503 | `VIDEO_VALIDATOR_UNAVAILABLE` | ffprobeがない |
| 500 | `INTERNAL_ERROR` | 保存・分析アダプターなどの処理失敗 |

ffprobeによる確認は、動画ストリームと幅・高さが読み取れるかの検査です。
顔の有無、画質、全フレームのデコード可否はこの段階では判定しません。

## v2の測定登録と履歴

起動と同じデータディレクトリ・分析モードで利用者を登録します。以下は開発用の例です。

```bash
python -m fatigue_analysis_api.measurements --data-dir data --mode sample --purpose sample --schema v2 u01 '利用者A'
```

Dockerで起動した場合は、同じCompose設定の `exec api` で上記モジュールを実行します。`--data-dir` と `--mode` を省くと、APIと同じ環境変数を参照します。

| API | 入出力 |
| --- | --- |
| `GET /v2/users` | `users` に利用者の `user_id` と `name` を返す。 |
| `POST /v2/users` | JSONに `name` を指定して登録する。HTTP 201でサーバーが発行した `user_id` と `name` を返す。 |
| `POST /v2/analyses` | クエリに `user_id`、時差付きの `captured_at` を指定し、本文に動画のバイナリを送る。 |
| `GET /v2/users/{user_id}/measurements` | `measurements` に撮影日時が新しい順の測定を返す。`baseline_measurement_id` は現在の基準測定IDで、未設定時は `null`。 |
| `PUT /v2/users/{user_id}/baseline` | JSONの `measurement_id` に本人の測定IDを指定する。 |

```bash
curl --fail-with-body \
  -X POST 'http://127.0.0.1:8000/v2/analyses?user_id=u01&captured_at=2026-12-03T00:15:00Z' \
  -H 'Content-Type: video/mp4' \
  --data-binary '@sample.mp4'
```

v2の分析応答は `schema_version: "2.0"` で、保存された測定の `measurement_id`、`user_id`、UTCの `captured_at` を `measurement` に返します。測定IDは分析IDと同じ値です。`partial`、`failed`、DBの保存エラーでは `measurement` は `null` になります。

`captured_at` の欠落は HTTP 400 / `INVALID_ANALYSIS_REQUEST`、形式不正や時差の欠落は HTTP 400 / `INVALID_CAPTURED_AT` です。どちらも `error.stage=request` で、動画の分析を開始する前に返します。

利用者登録で同じ表示名がすでにある場合は HTTP 409 / `USER_NAME_EXISTS` を返します。別人であることを確認して登録する場合は、JSONに `"allow_duplicate": true` を指定します。既存の利用者IDを指定する登録や表示名の更新には、上記のサーバー用コマンドを使います。

分析に成功した測定を、明示的に選択したSQLite DBに保存します。旧DBの自動作成・移行は通常のサーバ起動では行いません。

`measurements` に測定と分析条件、`measurement_features` に測定ID・特徴量ID・値を同じトランザクションで登録します。実分析では各AUのトレンド平均・分散・ピーク頻度を全件保存し、算出不能な値はNULLとします。成功・部分成功は従来どおり選定特徴量で判定し、成功した測定だけを登録します。比較用の取得時には、その時点の選定マップにあるIDで明細を検索します。

### 比較モジュールへ渡す測定データ

サーバ内部では `MeasurementStore.get_measurement(user_id, measurement_id)` で1件を読み出せます。返す `MeasurementSnapshot` は `measurement_id`、`user_id`、UTCの `captured_at`、特徴量IDから値を引ける `features`、分析条件の `metadata` を持ちます。参照できる測定が見つからなければ `None` を返します。

[比較モジュールの入力例](examples/comparison-input.json) は、合成した比較元 `reference` と比較先 `target` の2件です。それぞれを辞書として読み込めば、DBやAPIを起動せずに比較関数を検証できます。

## 設定とデータの扱い

| サーバ環境変数 | 既定値 | 用途 |
| --- | --- | --- |
| `FF_API_DATA_DIR` | 作業ディレクトリの`data`（Docker内は`/data`） | 動画と測定結果DBの保存先 |
| `API_MAX_UPLOAD_BYTES` | `268435456`（256 MiB） | 動画本体の上限。Content-Lengthなしでも適用 |
| `FF_API_FFPROBE` | `ffprobe` | ffprobe実行ファイルのパス。Docker版では変更不要 |
| `API_HOST` | `127.0.0.1` | Composeでの公開先アドレス |

- 保存が途中で失敗したデータや、動画確認に失敗したファイルは削除します。
- 分析と応答生成が成功した動画は`data/01_raw/processed_movie/`へ、動画確認後の分析失敗は`data/01_raw/failed_movie/`へ移します。元動画を保管し、移動先の同名ファイルは上書きしません。
- ロックを取得してから未処理ディレクトリを確認します。動画または受信途中の`.part`が残る場合は、本文を保存せずHTTP 409 / `PENDING_VIDEO_EXISTS`を返します。残存ファイルを自動削除しません。
- ロックは受信・検証・分析・応答生成・動画の移動まで保持します。v2で測定を保存する場合はDBへの登録まで保持します。クライアントが切断しても分析スレッドが終了するまで解放しません。移動に失敗した場合は入力を残すため、管理者が原因を確認するまで新規受付は止まります。
- ロックは単一APIプロセス内で有効です。複数APIプロセスや、同じdataへ手動実行するffspaceとの排他は対象外です。将来のワーカー・処理待ち管理は今回実装しません。
- `data/`、撮影動画、仮想環境、個人用`.env`、ログはGitとDockerのビルド対象から除外します。
- アプリのログは発行ID・ステータス・エラーコードを中心とし、動画本体・元のファイル名・個人識別情報を出しません。
  例外の詳細はクラス名だけを返し、ローカルパスや例外文は返しません。起動例ではHTTPアクセスログも無効にしています。

## 実分析への接続

### PowerShellなど、Dockerホスト上でAPIを起動する

`fatigue-analysis-kit`直下で、Kedroイメージを最新コードからビルドしてください。
APIのPython環境には `pip install -e './api' python-dotenv` でこのAPIと環境ファイルの読み込み機能を入れておきます。
ホストでPythonを直接起動するときは、Git管理外の `.env` に次の設定を置きます。

```dotenv
FF_ANALYSIS_MODE=real
FF_API_PROJECT_DIR=C:/path/to/fatigue-analysis-kit
FF_API_DATA_DIR=C:/path/to/fatigue-analysis-kit/data
FF_ENV=<分析設定フォルダ名>
FF_PIPELINE=extract_all_features
API_SELECTED_FEATURES_VERSION=261206_ddi
DOCKER_COMPOSE_PROJECT=fatigue-analysis-kit
```

```powershell
docker compose --project-name fatigue-analysis-kit build kedro
python -m uvicorn fatigue_analysis_api.app:app --env-file .env --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

別PCへ公開する場合は `--host` にサーバーの公開アドレスを指定します。
動画の検査に使う`ffprobe`と、`docker compose`がPATH上に必要です。

### Docker上で実分析APIを起動する

APIコンテナにはDocker CLIとComposeプラグインを含めています。
`compose.yaml` と同じ場所にGit管理外の `.env` を置きます。初回は `.env.example` をコピーして編集できます。
`FF_ENV` は採用した分析設定フォルダ、`DOCKER_HOST_PROJECT_DIR` は **そのチェックアウトのDockerホスト上の絶対パス**、
`API_HOST` は公開アドレスです。UbuntuやWSLでは `DOCKER_UID`、`DOCKER_GID`、`DOCKER_SOCKET_GID` もホストの値に合わせます。
`API_SELECTED_FEATURES_VERSION` と、実分析時の `DOCKER_COMPOSE_PROJECT` は省略できません。旧設定名は使用できないため、既存の `.env` も新しい名前に変更してください。

Windowsでは次を実行します。

```powershell
.\scripts\start-real-api.ps1
```

Ubuntuでは次を実行します。

```bash
bash scripts/start-real-api.sh
```

次回起動時のAPI設定を表示するときは `-Config` または `--config`、取得とビルドを省き既存イメージで起動するときは `-NoBuild` または `--no-build` を指定します。
スクリプトはComposeへ `.env` を指定し、対象の設定環境変数を呼び出し元から起動設定に引き継ぎません。
この構成のAPIはホストのDockerソケットにアクセスできるため、既存の信頼できる
利用範囲で運用してください。ffspaceをAPIと並行して手動起動しないでください。
既に別のAPIが8000番で起動している場合は、既存サービスを適切に切り替えてから起動します。

### OpenFaceのモデルを読み込めないとき

HTTP 500 / `ANALYSIS_FAILED` で `error.stage=au_extraction` の場合は、`data/02_intermediate/api_runs/<analysis_id>.au_extraction.log` を開きます。`Could not find CEN patch experts` が出て、対象のモデルファイルがイメージ内にある場合は、OpenFaceの実行ユーザーが読み取れるか確認します。

開発環境でモデルの権限が原因と確認できた場合は、一時的にサーバーのGit管理外の `.env` に `DOCKER_OPENFACE_USER=0:0` を設定できます。Docker版では一括起動スクリプトの `-NoBuild` / `--no-build` で設定を反映します。ホストで直接起動した場合は、`--env-file .env` を指定してAPIを起動し直します。本番の非root対応は [モデル権限の修正タスク](https://app.notion.com/p/42b864fc29e68192b947ca5dc01a500e) で扱います。

### 実行内容と結果の識別

- 実分析のv2は `select_movie` → 選択動画名の照合 → OpenFace → `extract_all_features` の順です。実行マニフェストが指す最終出力 `integrated_feature` の版と動画IDを確認して保存し、選定マップのIDでDBから取得した値をマップ順に返します。
- v1も OpenFace の後に `extract_all_features` を実行し、API 側で選定とレスポンス生成を行います。特徴量算出のPipelineは `.env` の `FF_PIPELINE` を正本とし、実行・応答・DB保存に同じ名前を使います。上記は `extract_all_features` を指定した場合です。互換性のためリクエストの `pipeline` は任意項目として受理しますが、値を無視します。Tkinterは送信しません。
- 現行のOpenFaceスクリプトとの整合性のため、環境の入力・一時・AU結果ディレクトリは共通の標準パスを使います。AUモデルは採用環境の`openface.au_model`を使います。
- 工程別ログと出力マニフェストは`data/02_intermediate/api_runs/`にあります。
- `API_STAGE_TIMEOUT`は1工程あたりの上限秒数（既定600）です。超過時はそのリクエスト固有名のコンテナを停止・除去します。停止を確認できなければ入力を残し、次の受付を拒否します。`ANALYSIS_STOP_UNCONFIRMED`の際は残存コンテナを確認してから復旧してください。
- `parameter_set_id` はKedroに渡した `FF_ENV` を保存・返却します。`FF_API_PARAMETER_SET_ID` は使用しません。`analysis_version` は引き続き `FF_ANALYSIS_VERSION`（未指定時null）です。過去レコードを現在の設定で自動補正することはありません。実行マニフェストで裏付けられる場合のみ個別に補正します。比較時の `analysis_version` 欠損警告は出さず、両測定で指定済みの値が異なる場合だけ警告します。
- 実分析は `FF_PIPELINE` が必須です。Pipelineを更新する場合も、最終出力が版付きの `integrated_feature` である契約を維持してください。サンプルモードは従来どおり `daily` です。

`app.py`が通信、`storage.py`が受信ファイルの保存、`video.py`が動画確認、`analysis.py`が分析アダプター、
`models.py`がレスポンスの型を担当します。
`create_app(analyzer=...)`に`Analyzer`インターフェースを満たす実装を渡すことで、
通信と保存の処理を変えずに`SampleAnalyzer`を置き換えられます。

アダプターが返す特徴量の一部だけ失敗した場合は`partial`として、数値と特徴量別のエラーを保持します。
有効な値が一つもない場合も、特徴量別の失敗情報は残して`failed`を返します。
`compose_analysis.py`が実分析の工程制御を担います。プロセス内ロック・動画保管は
HTTP側に残し、将来ワーカーを導入するときはこの分析アダプターを再利用できます。

## テスト

```bash
python -m pytest api/tests -q
```

動画の保存、容量上限、エラー応答、パラメータ上書きの拒否、同時依頼の拒否、部分成功を確認します。
ffmpegとffprobeがある環境では、単色の人工動画を一時生成して、動画確認までの結合テストも行います。
研究データ・撮影動画・個人情報をテスト用ファイルとしてコミットする必要はありません。

比較取得APIと選定バージョンの仕様は [COMPARISONS.md](COMPARISONS.md) を参照してください。
