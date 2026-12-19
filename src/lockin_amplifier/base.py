"""锁相放大器的公共 Core 通信与型号分派。"""

import logging
import math
import re
import time
from typing import TYPE_CHECKING, Literal, Optional, cast

from hardware_gate import require_hardware_access
from hardware_gate.journal import journaled

logger = logging.getLogger(__name__)

#: 断开后设备过约 2 s 才放开（2026-12-19 在 MFLI dev32501 上实测），这期间再连报「In use」，等它放开。
RELEASE_TIMEOUT_S = 6.0
RELEASE_POLL_S = 0.3

if TYPE_CHECKING:
    from zhinst.core import ziDAQServer

# zhinst 在首次导入时会输出大量日志，暂时压制
import warnings
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    try:
        import zhinst.core as _zi
    except ImportError:
        _zi = None


def _driver_class(model: str):
    from .hf2 import HF2Instrument
    from .mfli import MFLIInstrument

    drivers = {"HF2": HF2Instrument, "MFLI": MFLIInstrument}
    model = model.upper()
    if model not in drivers:
        raise ValueError(f"不支持的锁相放大器型号: {model}")
    return drivers[model]


def lockin_capabilities(model: str, options: list[str] | None = None) -> dict:
    """返回对应驱动的硬件能力；实际选件以连接后回读为准。"""
    return _driver_class(model)._capabilities(options)


@journaled
class LockinInstrument:
    """Zurich Instruments 锁相放大器连接封装.

    通过 LabOne ziDAQServer 与 HF2 / MFLI 设备通信。
    使用节点树 (node tree) 进行配置和数据读取。

    参数
    ----------
    host : str
        LabOne 数据服务器地址，默认 127.0.0.1
    port : int
        数据服务器端口，旧入口默认 8005
    api_level : int
        API 级别，旧入口默认 1；具体驱动声明各自默认值
    device_id : str
        设备 ID，例如 "dev18246"
    """

    # 保留直接构造旧 LockinInstrument 时的 HF2 默认值。
    model = "HF2"

    def __init__(
        self,
        host: str = '127.0.0.1',
        port: int = 8005,
        api_level: int = 1,
        device_id: str = "dev18246",
        interface: str = "PCIe",
        acquisition_mode: str = "auto",
    ):
        self.host = host
        self.port = port
        self.api_level = api_level
        self.device_id = device_id.lower()
        self.interface = interface
        from .acquisition import ACQUISITION_MODES
        if acquisition_mode not in ACQUISITION_MODES:
            raise ValueError("acquisition_mode 必须为 auto、daq 或 scope")
        self.acquisition_mode = acquisition_mode
        self._acquisition_stream_settings = None
        self.acquisition_requests = ()

        self._daq: Optional["ziDAQServer"] = None
        self.capabilities = lockin_capabilities(self.model)

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def _connect_device(self, server: "ziDAQServer") -> None:
        """让数据服务器连接设备；设备刚断开、还没放开时短暂重试，一直被占用则抛出原错误。"""
        deadline = time.monotonic() + RELEASE_TIMEOUT_S
        while True:
            try:
                server.connectDevice(self.device_id, cast("Literal['USB', 'PCIe', '1GbE']", self.interface))
                return
            except RuntimeError as exc:
                if "in use" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
            time.sleep(RELEASE_POLL_S)

    def connect(self) -> None:
        """连接到 LabOne 数据服务器并连接设备."""
        if _zi is None:
            raise RuntimeError(
                "zhinst 包未安装。请运行: pip install zhinst"
            )
        logger.info(
            "正在连接 LabOne 数据服务器 %s:%s (API Level %s)",
            self.host, self.port, self.api_level,
        )
        if self.connected:
            return
        require_hardware_access(f"锁相 {self.device_id} @ {self.host}:{self.port}")
        # API Level 与接口名来自设备库，取值由 LabOne 在连接时校验。
        server = _zi.ziDAQServer(self.host, self.port, cast("Literal[0, 1, 4, 5, 6]", self.api_level))
        try:
            self._connect_device(server)
            actual_model = server.getString(f"/{self.device_id}/features/devtype").upper()
            if not actual_model.startswith(self.model):
                raise ValueError(f"配置型号 {self.model} 与实际设备 {actual_model} 不一致")
            options = re.split(r"[,;\s]+", server.getString(f"/{self.device_id}/features/options"))
            self.capabilities = lockin_capabilities(self.model, [item for item in options if item])
            self._daq = server
            from .acquisition import select_acquisition
            for request in self.acquisition_requests:
                plan = select_acquisition(self.model, self.capabilities, request.config(),
                                          request.requested_rate, request.demod_index, self.acquisition_mode)
                logger.info("采集预检 %s: %s，请求 %.6g Sa/s，预计 %.6g Sa/s", request.stage,
                            plan.module.upper(), plan.requested_rate, plan.estimated_rate)
                print(f"采集预检 {request.stage}: {plan.module.upper()}，请求 {plan.requested_rate:g} Sa/s，预计 {plan.estimated_rate:g} Sa/s", flush=True)
            logger.info("已连接设备 %s (接口: %s)", self.device_id, self.interface)
        except Exception:
            try:
                server.disconnectDevice(self.device_id)
            except Exception:
                logger.warning("连接失败后的设备断开未成功", exc_info=True)
            try:
                server.disconnect()
            except Exception:
                logger.warning("连接失败后的数据服务器断开未成功", exc_info=True)
            self._daq = None
            raise

    def disconnect(self) -> None:
        """断开设备连接和数据服务器连接."""
        if self._daq is not None:
            from .acquisition import restore_demod_streams
            restore_error = None
            try:
                restore_demod_streams(self)
            except Exception as exc:
                logger.exception("断开前解调数据流恢复失败")
                restore_error = exc
            server, self._daq = self._daq, None
            try:
                server.disconnectDevice(self.device_id)
            except Exception:
                logger.warning("设备断开未成功", exc_info=True)
            try:
                server.disconnect()
            except Exception:
                logger.warning("数据服务器断开未成功", exc_info=True)
            logger.info("已断开连接")
            if restore_error is not None:
                raise restore_error

    @property
    def connected(self) -> bool:
        """是否已连接."""
        return self._daq is not None

    @property
    def daq(self):
        """底层 ziDAQServer 实例."""
        return self._daq

    def __enter__(self) -> "LockinInstrument":
        self.connect()
        return self

    def __exit__(self, *args) -> None:
        try:
            self.disconnect()
        except Exception:
            if args[1] is None:
                raise
            logger.exception("异常退出后的锁相连接清理失败")

    @property
    def output_mixers(self) -> tuple[int, ...]:
        """信号输出的混频分量编号，即 ``sigouts/<n>/amplitudes/<编号>`` 存在的那些。"""
        return tuple(range(int(self.capabilities["demodulators"])))

    # ------------------------------------------------------------------
    # 节点路径辅助
    # ------------------------------------------------------------------

    def node_path(self, *parts: str) -> str:
        """构建完整的节点路径."""
        return "/" + "/".join(str(p).strip("/") for p in parts)

    def demod_path(self, idx: int = 0) -> str:
        """解调器节点基路径."""
        self.validate_index("demodulators", idx)
        return f"/{self.device_id}/demods/{idx}"

    def osc_path(self, idx: int = 0) -> str:
        """振荡器节点基路径."""
        self.validate_index("oscillators", idx)
        return f"/{self.device_id}/oscs/{idx}"

    def sig_in_path(self, idx: int = 0) -> str:
        """输入通道节点基路径."""
        self.validate_index("voltage_inputs", idx)
        return f"/{self.device_id}/sigins/{idx}"

    def sig_out_path(self, idx: int = 0) -> str:
        """输出通道节点基路径."""
        self.validate_index("signal_outputs", idx)
        return f"/{self.device_id}/sigouts/{idx}"

    def aux_out_path(self, idx: int = 0) -> str:
        """辅助输出节点基路径."""
        self.validate_index("aux_outputs", idx)
        return f"/{self.device_id}/auxouts/{idx}"

    def validate_index(self, capability: str, index: int) -> None:
        if not isinstance(index, int) or not 0 <= index < self.capabilities[capability]:
            raise ValueError(f"{self.model} 的 {capability} 不支持索引 {index}")

    def validate_frequency(self, frequency: float) -> None:
        if not math.isfinite(frequency) or not 0 <= frequency <= self.capabilities["max_frequency_hz"]:
            raise ValueError(f"{self.model} 频率必须在 0 到 {self.capabilities['max_frequency_hz']:g} Hz 内")

    # ------------------------------------------------------------------
    # 节点读写
    # ------------------------------------------------------------------

    def _require_connected(self) -> "ziDAQServer":
        """返回已连接的 ziDAQServer；未连接时抛出 RuntimeError。"""
        daq = self._daq
        if daq is None:
            raise RuntimeError("未连接到数据服务器，请先调用 connect()")
        return daq

    def set_int(self, path: str, value: int) -> None:
        """设置整数节点."""
        daq = self._require_connected()
        logger.debug("setInt %s = %s", path, value)
        daq.setInt(path, value)

    def set_double(self, path: str, value: float) -> None:
        """设置双精度节点."""
        daq = self._require_connected()
        logger.debug("setDouble %s = %s", path, value)
        daq.setDouble(path, value)

    def set_string(self, path: str, value: str) -> None:
        """设置字符串节点."""
        daq = self._require_connected()
        logger.debug("setString %s = %s", path, value)
        daq.setString(path, value)

    def get_int(self, path: str) -> int:
        """读取整数节点."""
        daq = self._require_connected()
        value = daq.getInt(path)
        logger.debug("getInt %s -> %s", path, value)
        return value

    def get_double(self, path: str) -> float:
        """读取双精度节点."""
        daq = self._require_connected()
        value = daq.getDouble(path)
        logger.debug("getDouble %s -> %s", path, value)
        return value

    def get_string(self, path: str) -> str:
        """读取字符串节点."""
        daq = self._require_connected()
        value = daq.getString(path)
        logger.debug("getString %s -> %s", path, value)
        return value

    def sync(self) -> None:
        """同步：阻塞直到所有 set 命令生效."""
        daq = self._require_connected()
        daq.sync()

    # ------------------------------------------------------------------
    # 流式数据
    # ------------------------------------------------------------------

    def subscribe(self, path: str) -> None:
        """订阅节点以获取流式数据."""
        daq = self._require_connected()
        logger.debug("subscribe %s", path)
        daq.subscribe(path)

    def unsubscribe(self, path: str) -> None:
        """取消订阅."""
        daq = self._require_connected()
        logger.debug("unsubscribe %s", path)
        daq.unsubscribe(path)

    def poll(self, recording_time: float, timeout: int = 500, flat: bool = True) -> dict:
        """从订阅节点轮询累积数据.

        参数
        ----------
        recording_time : float
            记录时间 (s)
        timeout : int
            超时时间 (ms)
        flat : bool
            是否展平返回字典

        返回
        -------
        dict
            包含各订阅节点数据的字典
        """
        daq = self._require_connected()
        # 存根重载只收关键字 flat；运行时签名 poll(recording_time_s, timeout_ms, flags=0, flat=False) 接受位置参数。
        data = daq.poll(recording_time, timeout, 0, flat)  # pyright: ignore[reportCallIssue]
        return data

    def get_sample(self, path: str) -> dict:
        """获取单个解调样本."""
        daq = self._require_connected()
        return daq.getSample(path)

    # ------------------------------------------------------------------
    # 设备信息
    # ------------------------------------------------------------------

    @property
    def clockbase(self) -> float:
        """ADC 时钟基准 (Hz)，用于时间戳转换到秒."""
        return _driver_class(self.model)._read_clockbase(self)

    @property
    def idn(self) -> str:
        """设备标识."""
        return self.get_string(f"/{self.device_id}/features/devtype")

    # ------------------------------------------------------------------
    # 系统设置
    # ------------------------------------------------------------------

    def set_extclk(self, enabled: bool) -> None:
        """设置外部时钟源.

        True  = 使用外部 10 MHz 参考时钟
        False = 使用内部时钟

        参数
        ----------
        enabled : bool
        """
        self.set_int(f"/{self.device_id}/system/extclk", 1 if enabled else 0)
        self.sync()
        logger.info("时钟源: %s", "外部 10 MHz" if enabled else "内部时钟")

    def get_extclk(self) -> bool:
        """读取当前是否使用外部时钟源."""
        return bool(self.get_int(f"/{self.device_id}/system/extclk"))
