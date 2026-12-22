#
""""""

from albuswall.configue import configclass
from albuswall.configue.bootstrap import CONFIG_FILE_NAME, Files, Paths
from albuswall.core import Application, Container

from .connector import (
    CACHE_SCHEMA_FILE,
    CACHE_SCHEMA_VERSION,
    SCHEMA_VERSION,
    Connector,
)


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
    """登记两个连接器：``db``（主库）与 ``cache_db``（缓存库）。

    两个库都是「[path] 目录 + [files] 文件名」拼出来的，值与其它内置项同源：
    目录来自 ``Paths()``（``[path] data`` / ``[path] cache``），文件名来自
    ``Files()``（``[files] db`` / ``[files] cache_db``）。所以换库位置 / 改文件名
    是配置层的事，这里不写死任何路径。

    为什么缓存库是独立文件：它的内容（导入候选）是派生数据——整份删掉只会
    丢导入进度，不会丢用户数据。它和主库之间没有外键（跨库约束表达不出来），
    因此也不存在"删了缓存库会破坏主库"的引用。

    两个库的**版本策略**也是分开的（在各自的 Connector 上声明）：

    * 主库：``schema_version=SCHEMA_VERSION`` + ``migrate=True``。库比代码旧时
      按 ``migrations`` 目录的更新脚本自动升级（并打印 WARNING），库比代码新则
      拒绝启动。
    * 缓存库：``schema_version=CACHE_SCHEMA_VERSION`` +
      ``rebuild_on_mismatch=True``。版本对不上就整份删掉按缓存 schema 重建
      （并打印 WARNING）—— 派生数据不写迁移脚本。
    """
    def _make_connector() -> Connector:
        # 类视图读默认命名空间里的 ``[files] db`` / ``[path] data``：
        # register_database 在 _boot 的 setup_config 之后（phase 6）才调用，
        # 此时两张表已就位；没有配置器（单测 / 最小装配）时退回平台目录。
        return Connector(
            Paths().data / Files().db,
            must_exist=bool(_settings()["must_exist"]),
            schema_version=SCHEMA_VERSION,
            migrate=True,
        )

    def _make_cache_connector() -> Connector:
        # 缓存库落在 ``[path] cache``（"可以随时重建的派生文件"目录），
        # 用缓存库自己的 schema 和**自己的**版本号；``must_exist`` 不适用：
        # 缓存库天生可缺，缺了就当空的建出来。
        return Connector(
            Paths().cache / Files().cache_db,
            schema_file=CACHE_SCHEMA_FILE,
            schema_version=CACHE_SCHEMA_VERSION,
            rebuild_on_mismatch=True,
        )

    container.register("db", _make_connector, returns=Connector)
    container.register("cache_db", _make_cache_connector, returns=Connector)

    @Application.on_init
    def _keep_db_alive():
        container.get("db").keep_alive()  # 主线程持锚
        container.get("cache_db").keep_alive()

    @Application.on_exit
    def _release_db_alive():
        container.get("cache_db").release_keep_alive()
        container.get("db").release_keep_alive()
