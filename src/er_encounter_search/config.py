"""保存先、設定ファイル、APIキーの読み込み。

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
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_DIR_NAME = "er_encounter_search"
CONFIG_FILE_NAME = "config.json"
DB_FILE_NAME = "encounters.db"
# 既定の保存先に置く、今の保存先の記録
LOCATION_FILE_NAME = "location.json"
LOCATION_KEY = "data_dir"
ENV_API_KEY = "ER_API_KEY"
DEFAULT_API_KEY_RELATIVE_PATH = Path("data") / "private" / "my_x_api_key.txt"
DEFAULT_RATE_PER_SEC = 1.0
DEFAULT_TARGET_MODES = (2, 3)
# 方式A の検索結果から bot を除くか(PLAN.md 2.1節。実データで判定できると分かったので既定は ON)
DEFAULT_EXCLUDE_BOTS = True


class ConfigError(Exception):
    """設定ファイルの内容が不正。"""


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
    """config.json の内容。"""

    my_nickname: str | None = None
    rate_per_sec: float = DEFAULT_RATE_PER_SEC
    target_modes: list[int] = field(default_factory=lambda: list(DEFAULT_TARGET_MODES))
    api_key_file: str | None = None
    exclude_bots: bool = DEFAULT_EXCLUDE_BOTS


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


def loadConfig(path: Path) -> AppConfig:
    """設定ファイルを読む。ファイルがなければ既定値を返す。"""
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"設定ファイルを読めません: {path}") from error
    if not isinstance(raw, dict):
        raise ConfigError(f"設定ファイルの形式が不正です: {path}")

    config = AppConfig()
    my_nickname = raw.get("my_nickname")
    if my_nickname is not None:
        if not isinstance(my_nickname, str):
            raise ConfigError("my_nickname は文字列にしてください")
        config.my_nickname = my_nickname.strip() or None

    rate = raw.get("rate_per_sec", DEFAULT_RATE_PER_SEC)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0:
        raise ConfigError("rate_per_sec は正の数にしてください")
    config.rate_per_sec = float(rate)

    modes = raw.get("target_modes", list(DEFAULT_TARGET_MODES))
    if not isinstance(modes, list) or not all(
        isinstance(mode, int) and not isinstance(mode, bool) for mode in modes
    ):
        raise ConfigError("target_modes は整数の配列にしてください")
    config.target_modes = modes

    exclude_bots = raw.get("exclude_bots", DEFAULT_EXCLUDE_BOTS)
    if not isinstance(exclude_bots, bool):
        raise ConfigError("exclude_bots は true か false にしてください")
    config.exclude_bots = exclude_bots

    api_key_file = raw.get("api_key_file")
    if api_key_file is not None and not isinstance(api_key_file, str):
        raise ConfigError("api_key_file は文字列にしてください")
    config.api_key_file = api_key_file or None

    # db_path(DB だけを別の場所に置く、以前の設定)はなくした。値があれば、黙って別の DB で
    # 始めないように止める(古い設定ファイルの "db_path": null は、そのまま読む)
    if raw.get("db_path"):
        raise ConfigError(
            f"設定ファイルの db_path は使えなくなりました。DB({raw['db_path']})を保存先のフォルダ"
            f"({path.parent})に移し、設定ファイル({path})から db_path の行を消してください"
        )
    return config


def _writeJsonAtomically(path: Path, value: object) -> None:
    """JSON を書く(一時ファイルに書いてから置き換える)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def saveConfig(config: AppConfig, path: Path) -> None:
    """設定ファイルを書く(一時ファイルに書いてから置き換える)。"""
    _writeJsonAtomically(path, asdict(config))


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
