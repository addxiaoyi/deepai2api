"""滑块验证求解器（移植自 RegisterHub 的离线 OpenCV 滑块方案）。

对外暴露三个核心能力：

- ``find_gap``  —— 从背景图（PNG/JPEG 字节）里定位滑块缺口的左边缘 x 像素；
- ``build_track`` —— 生成拟人的三次贝塞尔拖动轨迹（先快后慢 + 过冲回拉 + 纵向抖动）；
- ``solve`` —— 串起「找缺口 → 生成轨迹」，返回可直接喂给浏览器事件层的求解结果。

设计取舍：
    整个模块只依赖 ``numpy`` 与 ``opencv-python``。二者缺失时在 import 阶段就抛出
    带安装提示的异常，而不是悄悄降级成假坐标——滑块求解一旦给出错误缺口位置，
    上层会对着错误位置拖动，比直接报错更难排查。
"""

from .solver import TrackPoint, build_track, find_gap, solve

__all__ = ["TrackPoint", "find_gap", "build_track", "solve"]
