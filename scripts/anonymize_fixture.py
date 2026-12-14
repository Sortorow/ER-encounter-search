"""フェーズ0(0-4): samples/ の生のレスポンスから、匿名化したテスト用フィクスチャを作る。

実際の API は呼ばない。samples/ にあるファイルを読み、tests/fixtures/ に書き出すだけ。

匿名化の方法
- 残すフィールドを決める方式(ホワイトリスト)にする。`killer` などのフィールドにも他人の
  ニックネームが入っているため、名前を探して置き換える方式では漏れが出る。
- 自分のニックネームは MyPlayer、他人は Player01 から順に置き換える。同じ人は、すべての
  ファイルで同じ仮名になる。
- gameId と next は、大小関係を保ったまま 1001 からの連番に置き換える。実際の試合を
  API で引いて、参加者の本当の名前を調べられないようにするため。
- userId は仮の値に置き換える。
- 書き出す前に、元のニックネーム、userId、gameId が出力に残っていないかを調べる。
  残っていれば、何も書き出さずに終わる。
- 標準出力には件数とキーの名前だけを出し、ニックネームの値は出さない。

使い方:
    .venv\\Scripts\\python scripts\\anonymize_fixture.py
    .venv\\Scripts\\python scripts\\anonymize_fixture.py --my-nickname <名前>
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SAMPLES_DIR = ROOT / "samples"
DEFAULT_OUT_DIR = ROOT / "tests" / "fixtures"

MY_PLACEHOLDER = "MyPlayer"
OTHER_PLACEHOLDER_FORMAT = "Player{:02d}"
USER_ID_PLACEHOLDER_FORMAT = "anon-user-id-{}"
FIRST_GAME_ID = 1001
# 部分文字列としての残りを調べる、ニックネームの最小の長さ(短い名前は偶然一致しやすいため)
MIN_SUBSTRING_CHECK_LENGTH = 4

# 残すフィールド(PLAN.md 2.1節の「使用するフィールド」と matchSize)
KEEP_TOP_LEVEL_KEYS = ("code", "message", "user", "userGames", "next")
KEEP_USER_KEYS = ("userId", "nickname")
KEEP_ROW_KEYS = (
    "gameId",
    "nickname",
    "matchingMode",
    "matchingTeamMode",
    "seasonId",
    "startDtm",
    "characterNum",
    "gameRank",
    "teamNumber",
    "preMade",
    "victory",
    "giveUp",
    "mlbot",
    "isMLBot",
    "botLevel",
    "matchSize",
)


@dataclass(frozen=True)
class Source:
    """出力するフィクスチャと、その元にする samples/ のファイルのパターン。"""

    pattern: str
    output_names: tuple[str, ...]  # パターンに一致したファイルを名前順に並べ、順に割り当てる


SOURCES = (
    Source("*_user_nickname_http200.json", ("user_nickname.json",)),
    Source("*_nickname_padded_spaces_http200.json", ("user_nickname_not_found.json",)),
    Source("*_user_games_http200.json", ("user_games_page1.json", "user_games_page2.json")),
    Source("*_game_rank_*_http200.json", ("game_rank.json",)),
    Source("*_game_normal_*_http200.json", ("game_normal.json",)),
)


class AnonymizeError(Exception):
    """入力が想定と違う、または匿名化に失敗した。メッセージにニックネームを含めない。"""


@dataclass
class Originals:
    """匿名化の前の値。出力に残っていないかを調べるために集める。"""

    nicknames: set[str] = field(default_factory=set)
    user_ids: set[str] = field(default_factory=set)
    game_ids: set[int] = field(default_factory=set)


@dataclass
class Report:
    dropped_top_level_keys: set[str] = field(default_factory=set)
    dropped_user_keys: set[str] = field(default_factory=set)
    dropped_row_key_count: int = 0


def loadJson(path: Path) -> dict[str, Any]:
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise AnonymizeError(f"{path.name}: 最上位がオブジェクトではありません")
    return body


def toGameIdInt(value: Any, where: str) -> int:
    """gameId や next を整数にする。数字でなければエラーにする。"""
    if isinstance(value, bool):
        raise AnonymizeError(f"{where}: 真偽値は扱えません")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise AnonymizeError(f"{where}: 数字ではありません({type(value).__name__})")


def collectOriginals(body: dict[str, Any], originals: Originals, where: str) -> None:
    """1つのレスポンスから、ニックネーム、userId、gameId を集める。"""
    user = body.get("user")
    if isinstance(user, dict):
        if isinstance(user.get("nickname"), str):
            originals.nicknames.add(user["nickname"])
        if isinstance(user.get("userId"), str):
            originals.user_ids.add(user["userId"])
    for row in body.get("userGames") or []:
        if not isinstance(row, dict):
            continue
        if isinstance(row.get("nickname"), str):
            originals.nicknames.add(row["nickname"])
        if "gameId" in row:
            originals.game_ids.add(toGameIdInt(row["gameId"], f"{where} の gameId"))
    if body.get("next") is not None:
        originals.game_ids.add(toGameIdInt(body["next"], f"{where} の next"))


class Anonymizer:
    def __init__(self, my_nickname: str, game_ids: set[int]):
        self.my_nickname = my_nickname
        self.nickname_map: dict[str, str] = {my_nickname: MY_PLACEHOLDER}
        self.user_id_map: dict[str, str] = {}
        # 大小関係を保つため、元の値の昇順に連番を振る
        self.game_id_map = {
            original: FIRST_GAME_ID + index for index, original in enumerate(sorted(game_ids))
        }
        self.report = Report()

    def nickname(self, original: str) -> str:
        if original not in self.nickname_map:
            other_count = len(self.nickname_map)  # 自分の分を除いた人数 + 1 になる
            self.nickname_map[original] = OTHER_PLACEHOLDER_FORMAT.format(other_count)
        return self.nickname_map[original]

    def userId(self, original: str) -> str:
        if original not in self.user_id_map:
            self.user_id_map[original] = USER_ID_PLACEHOLDER_FORMAT.format(
                len(self.user_id_map) + 1
            )
        return self.user_id_map[original]

    def gameId(self, original: Any, where: str) -> Any:
        """元の型(整数か数字の文字列か)を保ったまま置き換える。"""
        mapped = self.game_id_map[toGameIdInt(original, where)]
        return str(mapped) if isinstance(original, str) else mapped

    def row(self, raw: Any, where: str) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise AnonymizeError(f"{where}: userGames の要素がオブジェクトではありません")
        if not isinstance(raw.get("nickname"), str):
            raise AnonymizeError(f"{where}: nickname がありません")
        self.report.dropped_row_key_count += len(set(raw) - set(KEEP_ROW_KEYS))
        result: dict[str, Any] = {}
        for key in KEEP_ROW_KEYS:
            if key not in raw:
                continue
            if key == "nickname":
                result[key] = self.nickname(raw[key])
            elif key == "gameId":
                result[key] = self.gameId(raw[key], f"{where} の gameId")
            else:
                result[key] = raw[key]
        return result

    def body(self, raw: dict[str, Any], where: str) -> dict[str, Any]:
        self.report.dropped_top_level_keys |= set(raw) - set(KEEP_TOP_LEVEL_KEYS)
        result: dict[str, Any] = {}
        for key in KEEP_TOP_LEVEL_KEYS:
            if key not in raw:
                continue
            value = raw[key]
            if key == "user" and isinstance(value, dict):
                self.report.dropped_user_keys |= set(value) - set(KEEP_USER_KEYS)
                user: dict[str, Any] = {}
                if isinstance(value.get("userId"), str):
                    user["userId"] = self.userId(value["userId"])
                if isinstance(value.get("nickname"), str):
                    user["nickname"] = self.nickname(value["nickname"])
                result[key] = user
            elif key == "userGames" and isinstance(value, list):
                result[key] = [
                    self.row(item, f"{where} の {index + 1} 行目")
                    for index, item in enumerate(value)
                ]
            elif key == "next" and value is not None:
                result[key] = self.gameId(value, f"{where} の next")
            else:
                result[key] = value
        return result


def findLeaks(text: str, originals: Originals) -> dict[str, int]:
    """出力の文字列に、元の値が残っている件数を種類ごとに数える(値そのものは返さない)。"""
    leaks = {"nickname": 0, "userId": 0, "gameId": 0}
    for name in originals.nicknames:
        quoted = json.dumps(name, ensure_ascii=False)
        if quoted in text or (len(name) >= MIN_SUBSTRING_CHECK_LENGTH and name in text):
            leaks["nickname"] += 1
    for user_id in originals.user_ids:
        if user_id in text:
            leaks["userId"] += 1
    for game_id in originals.game_ids:
        if str(game_id) in text:
            leaks["gameId"] += 1
    return leaks


def resolveSources(samples_dir: Path) -> list[tuple[Path, str]]:
    """出力ごとに、元にするファイルを決める。数が合わなければエラーにする。"""
    pairs: list[tuple[Path, str]] = []
    for source in SOURCES:
        matches = sorted(samples_dir.glob(source.pattern))
        if len(matches) != len(source.output_names):
            raise AnonymizeError(
                f"{source.pattern} に一致するファイルが {len(matches)} 個あります"
                f"({len(source.output_names)} 個のはず)"
            )
        pairs.extend(zip(matches, source.output_names, strict=True))
    return pairs


def resolveMyNickname(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    from er_encounter_search.config import getConfigPath, loadConfig

    my_nickname = loadConfig(getConfigPath()).my_nickname
    if not my_nickname:
        raise AnonymizeError(
            "自分のニックネームが設定されていません。--my-nickname で指定してください"
        )
    return my_nickname


def run(samples_dir: Path, out_dir: Path, my_nickname: str) -> int:
    pairs = resolveSources(samples_dir)

    # 出力しないファイル(ニックネーム検索の確認用など)の名前も、漏れの検査に含める
    originals = Originals()
    for path in sorted(samples_dir.glob("[0-9][0-9]_*.json")):
        collectOriginals(loadJson(path), originals, path.name)
    if my_nickname not in originals.nicknames:
        raise AnonymizeError("設定の自分のニックネームが samples/ に見つかりません")

    anonymizer = Anonymizer(my_nickname, originals.game_ids)
    outputs: dict[str, str] = {}
    for path, output_name in pairs:
        body = anonymizer.body(loadJson(path), path.name)
        outputs[output_name] = json.dumps(body, ensure_ascii=False, indent=2) + "\n"
        rows = body.get("userGames") or []
        print(f"{path.name} -> {output_name}: code={body.get('code')} 行数={len(rows)}")

    leaks = findLeaks("".join(outputs.values()), originals)
    print(
        f"漏れの検査: ニックネーム {len(originals.nicknames)} 個、"
        f"userId {len(originals.user_ids)} 個、gameId {len(originals.game_ids)} 個を調べた"
        f" -> 残っていた数 {leaks}"
    )
    if any(leaks.values()):
        print("元の値が出力に残っているため、何も書き出しません。", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    for output_name, text in outputs.items():
        (out_dir / output_name).write_text(text, encoding="utf-8")

    report = anonymizer.report
    print(f"仮名にした人数: 自分 1 人、他人 {len(anonymizer.nickname_map) - 1} 人")
    print(f"落とした最上位のキー: {sorted(report.dropped_top_level_keys)}")
    print(f"落とした user のキー: {sorted(report.dropped_user_keys)}")
    print(f"落とした行のフィールド: 延べ {report.dropped_row_key_count} 個")
    print(f"書き出し先: {out_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="samples/ から匿名化したフィクスチャを作る")
    parser.add_argument("--samples", type=Path, default=DEFAULT_SAMPLES_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--my-nickname", help="省略すると設定ファイルの my_nickname を使う")
    args = parser.parse_args(argv)
    try:
        return run(args.samples, args.out, resolveMyNickname(args.my_nickname))
    except AnonymizeError as error:
        print(f"エラー: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
