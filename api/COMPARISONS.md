# 測定比較API

既存の分析応答は変更せず、保存済みの測定から比較結果を取得する。

| GET | 用途 |
| --- | --- |
| `/v2/users/{user_id}/measurements/{measurement_id}/comparisons` | 前回・基準比較を `previous` と `baseline` に返す |
| `/v2/users/{user_id}/comparisons?reference_id=...&target_id=...&method=0` | 任意の2測定を比較。methodは0=前回、1=基準（省略時0） |

呼び出し元のAPIが利用者を照合し、他人の測定・存在しない測定は404。比較関数自体は利用者IDを制限しない。前回は対象の撮影日時より厳密に前の最新測定。同時刻の候補は既存履歴と同じ測定ID降順で選ぶ。基準は現在設定されている測定。比較元がない欄はnull。

通常応答は `measurement_id, previous, baseline, advise` を持つ。adviseはnull。任意比較は比較結果1件を直接返す。

比較結果は `status, reference, target, features, summary, error, metadata`。reference/targetには測定IDと撮影日時、featuresには選定順に全特徴量の `id, label, reference, target, difference, describe` を含む。differenceはtarget-reference。数値は丸めない。

不変・逆方向も省略せずdescribeをnullにする。欠損・非数値・非有限値・差のオーバーフローが1件でもあれば、その比較はfailed。値と算出可能な差は残すが全describeをnullにし、errorのfeature_idsで問題を示す。前回と基準は独立に判定する。正常ならsucceeded、errorはnull。summaryは要約用の枠で、当面null。比較処理の失敗はHTTP 200の比較結果に記載する。

metadataには `selection_version` と `warnings` を必ず返す。pipeline、parameter_set_idについて、未設定ならunknown、異なる値ならmismatchをfield/reasonの組で返す。analysis_versionは両測定に値があり異なる場合だけmismatchを返し、片方または両方が未設定でも警告しない。警告なしは空配列。警告だけでは比較を失敗させない。

## システム側の選定設定

`api/config/selected_features_map/<version>/selected_features_map.yaml` を人間が作成する。`API_SELECTED_FEATURES_VERSION` は必須。`261206_ddi` は説明対象の9特徴量、`261101_ddi` は以前の21特徴量で、説明文がないためdescribeはnull。実験の成果物の自動採用は行わない。APIは実験内部YAMLを参照しない。

旧 `FF_SELECTED_FEATURES_MAP` は廃止。設定されていればエラーとなる。バージョン名は6桁日付とアンダースコアに続く英数字・ハイフン・アンダースコア。ファイルパスは受け付けない。全バージョンをGit管理する。FF_API_PROJECT_DIRはプロジェクトルートであり、マップファイルの任意パス指定ではない。

選定を変えると過去測定の読み出し結果も変わる。実分析では全特徴量を保存する従来設計を維持し、成功判定はその時点の選定対象に基づく。サンプル分析は既存どおり1特徴量の合成結果なので、9特徴量の比較には不足しfailedになる。

各項目のdescriptionが説明、unchangedが不変の上限（絶対差以下）。初期値は0。thresholdsは程度の昇順上限で、等号は小さい側、最大値超過は最後のdegreesに対応する。degreesの数はthresholdsより1つ多くする。現行9特徴量マップの閾値は0.01/0.1/0.5。程度文言は順に「少しだけ」「空文字」「かなり」、最大値超過も「かなり」。不変・逆方向は説明なし。実験用の暫定設定であり、特徴量ごとにYAMLから変更する。previous/baselineの文頭もYAMLで変更できる。

## 検証

`API_SELECTED_FEATURES_VERSION=261206_ddi` を環境変数に設定して `python -m pytest api/tests -q` でAPIと純粋関数を確認。`python -m pytest tests/test_comparison_feature_contract.py -q` は実際のextract_all_features Pipelineをcleansed_openface_timeseriesから実行し、全選定マップのIDをintegrated_featureの列と照合する。OpenFace・動画・本番DBは不要。Kedro、kedro-datasets、pandas、numpy、scipy、statsmodels等の実験テスト依存が必要。ノードの置換や本番設定ファイルへの書き込みは行わない。
