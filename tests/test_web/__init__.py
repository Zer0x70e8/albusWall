#
"""子包级测试目录（``tests/<pkg>/`` 有 ``__init__.py`` 就算一个子包）。

见根 ``conftest.py`` 的「两个维度」说明：

* ``pytest tests/test_web``              → 本子包的 bootstrap 层；
* ``pytest tests/test_web -m full``      → 本子包全部；
* ``pytest -m bootstrap``                → 连本子包一起，全项目冒烟。
"""
