#
""""""

from albuswall.configue import configclass
from albuswall.configue.bootstrap import CONFIG_FILE_NAME
from albuswall.configue.bootstrap import Files, Paths
from albuswall.core import Application, Container

from .connector import Connector


# noinspection bad-assignment
@configclass(CONFIG_FILE_NAME, ("db",))
class Config:
    """``[db]`` 段。

    ``db_file`` 在旧包里是 ``ConfigField("files", "db")``（挂在 ``[files]`` 段），
    迁移后由 ``configue.bootstrap`` 的 ``[files]`` 声明统一提供
    （``Files().db``），这里只留 ``[db]`` 自己的键。

    ``root = ConfigField("db", default={})`` 的「确保段存在」不再需要：
    新包只支持 2 层 path，空段由第一次写入时自然产生。
    """

    must_exist: bool = False


#: ``[db]`` 段的声明默认值（配置不可用时的兜底）。
_DEFAULTS: dict[str, object] = {"must_exist": False}


def _settings() -> dict[str, object]:
    """``[db]`` 段快照：类级 ``current``（``dict.get`` 语义），缺值退默认。"""
    return {
        name: Config.current(name, default)
        for name, default in _DEFAULTS.items()
    }


def register_database(
        container: Container
):
    def _make_connector() -> Connector:
        # 类视图读默认命名空间里的 ``[files] db`` / ``[path] data``：
        # register_database 在 _boot 的 setup_config 之后（phase 6）才调用，
        # 此时两张表已就位；没有配置器（单测 / 最小装配）时退回平台目录。
        return Connector(
            Paths().data / Files().db,
            must_exist=bool(_settings()["must_exist"]),
        )

    container.register("db", _make_connector, returns=Connector)

    @Application.on_init
    def _keep_db_alive():
        container.get("db").keep_alive()  # 主线程持锚

    @Application.on_exit
    def _release_db_alive():
        container.get("db").release_keep_alive()
