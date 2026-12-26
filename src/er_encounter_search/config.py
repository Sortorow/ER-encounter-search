"""保存先、設定ファイル、APIキーの読み込み。

設定ファイル(config.json。docs/PLAN.md 2.3節):
- 項目は AppConfig に定義する(setting_items.py)。項目を足すときに直すのは、そこだけ。
- 不正な項目は、その項目だけ既定値にする。JSON として読めなければ、全部を既定値にする。どちらも
  AppConfig.problems に、何を直したかを入れて返す(呼び出す側が、利用者に知らせる)。
- 知らない項目(新しい版のアプリが書いたもの)は、そのまま残して保存する。
- JSON として読めないファイルに保存するときは、元のファイルを config.json.broken に変えて残す。

保存先(docs/PLAN.md 13章「保存先を変える機能」):
- 設定ファイル(config.json)と DB(encounters.db)は、保存先のフォルダに置く。
- 既定の保存先は %APPDATA%/er_encounter_search。設定の画面で変えたときだけ、既定の保存先に
  location.json を置き、そこに今の保存先を書く(設定ファイルの場所は、設定ファイル自身には
  書けないため)。既定の保存先に戻したら消す。
- location.json に書いたフォルダがなければ(外付けのドライブを外したなど)、DataDirMissingError。
  黙って空の DB を作らないため。

APIキーは次の順に探す(docs/PLAN.md 2.3節)。キーの値はエラーにもログにも出さない。
  1. 環境変数 ER_API_KEY
  2. config.json の api_key_file に書かれたパス
  3. 既定のパス <アプリのルート>/data/private/my_x_api_key.txt
"""

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from er_encounter_search.domain import DEFAULT_MODES, MODE_NAMES, SELECTABLE_MODES
from er_encounter_search.setting_items import (
    ChoicesItem,
    FlagItem,
    NumberItem,
    SettingError,
    TextItem,
    iterSettings,
    settingField,
)

# 前の版の設定の項目(自分の名前)。DB のアカウントに移すまで残す(core/accounts.py)
LEGACY_NICKNAME_KEY = "my_nickname"
APP_DIR_NAME = "er_encounter_search"
CONFIG_FILE_NAME = "config.json"
# JSON として読めなかった設定ファイルを、残しておくときの名前
BROKEN_CONFIG_FILE_NAME = CONFIG_FILE_NAME + ".broken"
DB_FILE_NAME = "encounters.db"
# 既定の保存先に置く、今の保存先の記録
LOCATION_FILE_NAME = "location.json"
LOCATION_KEY = "data_dir"
ENV_API_KEY = "ER_API_KEY"
DEFAULT_API_KEY_RELATIVE_PATH = Path("data") / "private" / "my_x_api_key.txt"
# 以前の設定の項目。知らない項目と違い、保存するときに残さない
RETIRED_KEYS = frozenset({"db_path"})
BROKEN_CONFIG_PROBLEM = (
    f"設定ファイル({CONFIG_FILE_NAME})を JSON として読めないので、既定の設定を使っています"
    f"(設定を保存すると、元のファイルは {BROKEN_CONFIG_FILE_NAME} に名前を変えて残します)"
)


class ConfigError(Exception):
    """設定ファイルか保存先の記録を使えない(読めない、使えなくなった項目がある、など)。

    文にフォルダのパスが入るので、ログには書かない(app_log.py)。
    """


class DataDirMissingError(ConfigError):
    """location.json に書いた保存先のフォルダがない。"""

    def __init__(self, data_dir: Path):
        super().__init__(
            f"保存先のフォルダが見つかりません: {data_dir}"
            "(外付けのドライブなどにあるなら、つないでから起動し直してください)"
        )
        self.data_dir = data_dir


class ApiKeyNotFoundError(Exception):
    """APIキーがどこにも見つからない。"""


@dataclass
class AppConfig:
    """config.json の内容。

    項目を足すときは、ここに settingField() で1つ書く。設定ファイルの読み書き、設定の画面、CLI の
    config コマンドは、この定義を順に見て動く。
    """

    rate_per_sec: float = settingField(
        1.0,
        NumberItem(
            label="1秒あたりのリクエスト数",
            note="0.1〜1。API の上限は毎秒1回です。次の同期から使います",
            # 画面からは遅くする方向だけ。確認できている上限が毎秒1回のため
            form_min=0.1,
            form_max=1.0,
            cli_help="毎秒のリクエスト数(既定 1)",
        ),
    )
    target_modes: list[int] = settingField(
        list(DEFAULT_MODES),
        ChoicesItem(
            label="対象モード",
            # 文の途中で折り返さないように、文ごとに改行する
            note=(
                "選んだモードの試合だけ、参加者を取得します\n外しても、取得済みの人は検索できます"
            ),
            choices=SELECTABLE_MODES,
            names=MODE_NAMES,
        ),
    )
    api_key_file: str | None = settingField(
        None, TextItem(label="APIキーのファイル", in_form=False, is_private=True)
    )
    # 方式A の検索結果から bot を除くか(PLAN.md 2.1節。実データで判定できると分かったので既定は ON)
    exclude_bots: bool = settingField(
        True,
        FlagItem(label="検索結果から bot を除く", cli_help="検索結果から bot を除くか(既定 on)"),
    )
    write_log: bool = settingField(
        True,
        FlagItem(
            label="ログを残す",
            note=(
                "不具合の原因を調べるための記録です(「保存先」の er_encounter.log)\n"
                "APIキー、ニックネーム、API の応答の中身は書きません"
            ),
            cli_help="不具合を調べるためのログを残すか(既定 on)",
        ),
    )
    # このアプリが知らない項目。保存するときに、そのまま書き戻す
    extras: dict[str, object] = field(default_factory=dict)
    # 前の版の設定ファイルにあった自分の名前。DB に移すまでは、保存するときに書き戻す
    legacy_nickname: str | None = None
    # 読み込んだときに直したこと。1つが1文。値そのものは入れない
    problems: tuple[str, ...] = field(default=(), compare=False)


def describeForLog(config: AppConfig) -> str:
    """設定の一覧を、ログに書く文にする。名前やパスは、設定してあるかどうかだけにする。"""
    parts = []
    for name, item in iterSettings(config):
        value = getattr(config, name)
        if item.is_private:
            text = "(未設定)" if value is None else "(設定済み)"
        else:
            text = item.describe(value)
        parts.append(f"{name}={text}")
    return "、".join(parts)


@dataclass(frozen=True)
class ApiKeyResult:
    """見つかった APIキーと、その場所の説明(画面やログにはこちらだけを出す)。"""

    value: str
    source: str

    def __repr__(self) -> str:
        # キーの値を repr に出さない
        return f"ApiKeyResult(source={self.source!r})"


def getAppRoot() -> Path:
    """アプリのルート。ソース実行時はリポジトリのルート、exe 実行時は exe のあるフォルダ。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # src/er_encounter_search/config.py から3つ上がリポジトリのルート
    return Path(__file__).resolve().parents[2]


def getDefaultDataDir(env: Mapping[str, str] | None = None) -> Path:
    """既定の保存先(%APPDATA%/er_encounter_search)。保存先を変えたときの記録も、ここに置く。"""
    env = os.environ if env is None else env
    appdata = env.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / APP_DIR_NAME


def isSameDir(first: Path, second: Path) -> bool:
    """同じフォルダか(大文字と小文字、区切りの文字、相対と絶対の違いは同じとみなす)。"""
    try:
        if first.exists() and second.exists():
            return os.path.samefile(first, second)
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def getLocationPath(default_dir: Path | None = None) -> Path:
    return (default_dir if default_dir is not None else getDefaultDataDir()) / LOCATION_FILE_NAME


def getDataDir(default_dir: Path | None = None) -> Path:
    """今の保存先。記録(location.json)がなければ既定の保存先。

    記録を読めなければ ConfigError、記録のフォルダがなければ DataDirMissingError。
    """
    default = default_dir if default_dir is not None else getDefaultDataDir()
    location_path = getLocationPath(default)
    if not location_path.exists():
        return default
    try:
        raw = json.loads(location_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"保存先の記録を読めません: {location_path}") from error
    value = raw.get(LOCATION_KEY) if isinstance(raw, dict) else None
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ConfigError(f"保存先の記録の形式が不正です: {location_path}")
    data_dir = Path(value)
    if not data_dir.is_dir():
        raise DataDirMissingError(data_dir)
    return data_dir


def saveDataDir(data_dir: Path, default_dir: Path | None = None) -> None:
    """保存先を記録する。既定の保存先なら、記録を消す。"""
    default = default_dir if default_dir is not None else getDefaultDataDir()
    location_path = getLocationPath(default)
    if isSameDir(data_dir, default):
        location_path.unlink(missing_ok=True)
        return
    _writeJsonAtomically(location_path, {LOCATION_KEY: str(Path(os.path.abspath(data_dir)))})


def getConfigPath(data_dir: Path | None = None) -> Path:
    """設定ファイルのパス。data_dir を省くと、今の保存先(getDataDir)。"""
    return (data_dir if data_dir is not None else getDataDir()) / CONFIG_FILE_NAME


def getDbPath(data_dir: Path | None = None) -> Path:
    """DB のパス。data_dir を省くと、今の保存先(getDataDir)。"""
    return (data_dir if data_dir is not None else getDataDir()) / DB_FILE_NAME


def _readConfigObject(path: Path) -> dict[str, object] | None:
    """設定ファイルの中身。JSON のオブジェクトとして読めなければ None。

    ファイルを開けなければ OSError(壊れているのとは違うので、分けて扱う)。
    """
    content = path.read_bytes()
    try:
        raw = json.loads(content.decode("utf-8-sig"))
    except ValueError:
        return None
    return raw if isinstance(raw, dict) else None


def loadConfig(path: Path) -> AppConfig:
    """設定ファイルを読む。ファイルがなければ既定値を返す。

    不正な項目は既定値にして、problems で知らせる(モジュールの説明を参照)。
    ファイルを開けないときと、使えなくなった db_path に値があるときは ConfigError。
    """
    if not path.exists():
        return AppConfig()
    try:
        raw = _readConfigObject(path)
    except OSError as error:
        # 既定値で始めると、読めるようになったときに、正しい設定を上書きしてしまう
        raise ConfigError(f"設定ファイルを開けません: {path}({error.strerror or error})") from error
    if raw is None:
        return AppConfig(problems=(BROKEN_CONFIG_PROBLEM,))

    # db_path(DB だけを別の場所に置く、以前の設定)はなくした。値があれば、黙って別の DB で
    # 始めないように止める(古い設定ファイルの "db_path": null は、そのまま読む)
    if raw.get("db_path"):
        raise ConfigError(
            f"設定ファイルの db_path は使えなくなりました。DB({raw['db_path']})を保存先のフォルダ"
            f"({path.parent})に移し、設定ファイル({path})から db_path の行を消してください"
        )

    config = AppConfig()
    problems: list[str] = []
    known_names = {*RETIRED_KEYS, LEGACY_NICKNAME_KEY}
    nickname = raw.get(LEGACY_NICKNAME_KEY)
    if isinstance(nickname, str):
        config.legacy_nickname = nickname.strip() or None
    for name, item in iterSettings(config):
        known_names.add(name)
        if name not in raw:
            continue
        try:
            setattr(config, name, item.read(raw[name]))
        except SettingError as error:
            default = item.describe(getattr(config, name))
            problems.append(
                f"設定ファイルの {name} は、{error}。今は既定値の {default} を使っています"
            )
    config.extras = {key: value for key, value in raw.items() if key not in known_names}
    config.problems = tuple(problems)
    return config


def _writeJsonAtomically(path: Path, value: object) -> None:
    """JSON を書く(一時ファイルに書いてから置き換える)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def saveConfig(config: AppConfig, path: Path) -> None:
    """設定ファイルを書く(一時ファイルに書いてから置き換える)。知らない項目も書き戻す。

    今あるファイルを JSON として読めなければ、名前を変えて残してから書く(手で書いた内容を
    失わないように)。
    """
    if path.exists() and _readConfigObject(path) is None:
        path.replace(path.with_name(BROKEN_CONFIG_FILE_NAME))
    values = {name: getattr(config, name) for name, _item in iterSettings(config)}
    if config.legacy_nickname is not None:
        values[LEGACY_NICKNAME_KEY] = config.legacy_nickname
    _writeJsonAtomically(path, {**values, **config.extras})


def dropLegacyNickname(path: Path) -> None:
    """設定ファイルから、前の版の自分の名前だけを消す。ほかの項目は、不正な値もそのまま残す。"""
    raw = _readConfigObject(path) if path.exists() else None
    if raw is not None and raw.pop(LEGACY_NICKNAME_KEY, None) is not None:
        _writeJsonAtomically(path, raw)


def _readKeyFile(path: Path) -> str | None:
    """キーのファイルを読む。ないか空なら None。BOM と前後の空白・改行を取り除く。"""
    if not path.is_file():
        return None
    try:
        value = path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    return value or None


def resolveApiKey(
    config: AppConfig,
    env: Mapping[str, str] | None = None,
    app_root: Path | None = None,
) -> ApiKeyResult:
    """APIキーを決められた順に探す。見つからなければ ApiKeyNotFoundError。"""
    env = os.environ if env is None else env
    searched: list[str] = []

    env_value = (env.get(ENV_API_KEY) or "").strip()
    if env_value:
        return ApiKeyResult(env_value, f"環境変数 {ENV_API_KEY}")
    searched.append(f"環境変数 {ENV_API_KEY}")

    candidates: list[Path] = []
    if config.api_key_file:
        candidates.append(Path(config.api_key_file))
    root = app_root if app_root is not None else getAppRoot()
    candidates.append(root / DEFAULT_API_KEY_RELATIVE_PATH)

    for path in candidates:
        value = _readKeyFile(path)
        if value is not None:
            return ApiKeyResult(value, f"ファイル {path}")
        searched.append(f"ファイル {path}")

    raise ApiKeyNotFoundError(
        "APIキーが見つかりません。次の場所を探しました: " + " / ".join(searched)
    )


def describeApiKeyStatus(
    config: AppConfig,
    env: Mapping[str, str] | None = None,
    app_root: Path | None = None,
) -> str:
    """APIキーの状態を、画面や端末に出す文にする。キーの値は入れず、見つかった場所だけを書く。"""
    try:
        key = resolveApiKey(config, env, app_root)
    except ApiKeyNotFoundError as error:
        return str(error)
    return f"見つかりました({key.source})"
