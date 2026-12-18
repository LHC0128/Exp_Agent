"""线圈驱动解析层：实验按物理量键要驱动，映射决定由 DG 通道还是 MFLI 信号输出产生。

- 公共方法只覆盖两种源都能做的直流与普通正弦，只用这两种的实验写一份代码即可在两种源上运行。
- DG 专有的任意波、Burst、AM 与 MFLI 专有的 MF-MOD 经 ``require()`` 取专用句柄；取用的能力须在
  ``resolve_drive(needs=...)`` 与 ``ExperimentDefinition.drive_requirements`` 中事先声明。
- 接口单位 Vpp / V；MFLI 后端内部换算成 Vpk。
- 每次写输出前按映射键限值（MFLI 另加端口键 ``<设备库ID>_signal_output_<索引>``）校验 0、offset、
  offset±Vpk 全部电压点；DG 另校验 Vpp 本身。收尾归零走 ``validate_zero_write``。
- MFLI 写后回读，不符即抛 :class:`FieldDriveError`；DG 保持现有调用习惯，不回读。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ..common import load_safety_limits, validate_safety_limits, validate_zero_write
from ..devices import create_lockin, create_signal_generator, lockin_resource
from ..instrument_config import MAPPING_KEY_ALIASES
from .routed_signal_generator import RoutedSignalGenerator, SignalGeneratorRoute

if TYPE_CHECKING:
    from .session import DeviceSession

DC = "dc"
SINE = "sine"
BURST = "burst"
INFINITE_BURST = "infinite_burst"
ARBITRARY = "arbitrary"
AM = "am"
MFMOD = "mfmod"
CAPABILITY_ORDER = (DC, SINE, BURST, INFINITE_BURST, ARBITRARY, AM, MFMOD)
CAPABILITIES = frozenset(CAPABILITY_ORDER)
CAPABILITY_LABELS = {
    DC: "直流",
    SINE: "普通正弦",
    BURST: "Burst",
    INFINITE_BURST: "外触发无限 Burst（supports_infinite_burst）",
    ARBITRARY: "任意波（supports_arbitrary）",
    AM: "AM 调制",
    MFMOD: "MF-MOD 调相",
}
_DG_ONLY = frozenset({BURST, INFINITE_BURST, ARBITRARY, AM})

BACKEND_DG = "dg_channel"
BACKEND_MFLI = "mfli_signal_output"

MFLI_OUTPUT_RANGES_V = (0.01, 0.1, 1.0, 10.0)
_MFLI_MOD_IDX = 0
# MFLI 输出混频缺省用 Demod 2（索引 1），与 BasicCarrier 一致，留出读出 Demod 1（索引 0）。
_DEFAULT_MIXER = 1
_OFFSET_TOL_V = 1e-4
_PHASE_TOL_DEG = 0.02
_FREQ_REL_TOL = 1e-6


class FieldDriveError(RuntimeError):
    """驱动写入回读、能力取用或安全收尾不符合预期。"""


class DriveNotConnected(ValueError):
    """端点所在设备尚未连接，且调用方没有给 ``DeviceSession``（只查已连接设备、不新建连接）。"""


# ---------------------------------------------------------------------------
# 映射键、端点与能力（离线，无硬件）
# ---------------------------------------------------------------------------


def canonical_key(key: str) -> str:
    """别名换成本名：``rf_coil`` → ``Y_magnetic_field``。"""
    return MAPPING_KEY_ALIASES.get(key, key)


def mapping_entry(mapping: Mapping[str, Mapping[str, Any]], key: str) -> Mapping[str, Any]:
    """按本名取映射条目，本名缺失时取别名条目；都没有时抛 KeyError。"""
    canonical = canonical_key(key)
    for name in (canonical, key):
        if name in mapping:
            return mapping[name]
    raise KeyError(f"缺少物理量映射：{canonical}")


def normalize_requirements(
    requirements: Mapping[str, Iterable[str]],
) -> dict[str, frozenset[str]]:
    """把 ``{映射键: 能力}`` 规范成本名键与 frozenset，未知能力名直接拒绝；同名键能力取并集。"""
    result: dict[str, frozenset[str]] = {}
    for key, needs in requirements.items():
        normalized = normalize_needs(needs)
        canonical = canonical_key(str(key))
        result[canonical] = result.get(canonical, frozenset()) | normalized
    return result


def normalize_needs(needs: Iterable[str]) -> frozenset[str]:
    if isinstance(needs, str):
        raise TypeError("needs 必须是能力名集合，不能是单个字符串")
    result = frozenset(str(item) for item in needs)
    if not result:
        raise ValueError(f"needs 至少声明一项驱动能力；可选 {list(CAPABILITY_ORDER)}")
    if unknown := result - CAPABILITIES:
        raise ValueError(f"未知驱动能力 {sorted(unknown)}；可选 {list(CAPABILITY_ORDER)}")
    return result


def endpoint_backend(entry: Mapping[str, Any] | None) -> str | None:
    """映射条目对应的驱动后端；不是 DG 通道或 MFLI 信号输出时返回 None。"""
    if not entry:
        return None
    instrument = entry.get("instrument")
    if instrument == "signal_generator" and entry.get("channel") is not None:
        return BACKEND_DG
    if (instrument == "lockin_amplifier" and entry.get("signal_output_idx") is not None
            and str(entry.get("model", "")).upper() == "MFLI"):
        return BACKEND_MFLI
    return None


def installed_lockin_options(capabilities: Mapping[str, Any] | None) -> set[str]:
    """规范化锁相选件名称集合（移除 MF- 前缀）。"""
    options = (capabilities or {}).get("options") or ()
    return {str(item).strip().upper().removeprefix("MF-") for item in options if str(item).strip()}


def endpoint_capabilities(
    entry: Mapping[str, Any] | None,
    *,
    device_capabilities: Mapping[str, Any] | None = None,
) -> frozenset[str]:
    """离线判断映射端点能提供的驱动能力，预检与 :func:`resolve_drive` 共用。

    - DG 通道：dc、sine、burst、am 恒有；arbitrary、infinite_burst 按设备库 capabilities 的
      ``supports_arbitrary`` / ``supports_infinite_burst``，缺省视为不支持（沿用原预检判据）。
    - MFLI Signal Output：dc（offset）、sine、mfmod。mfmod 按选件核对 MF-MOD：连接后用驱动回读的
      ``device_capabilities``，离线用映射条目带出的设备库 ``capabilities.options``；两者都没有时视为可用。
    - 其他端点（含 HF2 信号输出）返回空集。
    """
    backend = endpoint_backend(entry)
    if backend == BACKEND_DG:
        assert entry is not None
        declared = entry.get("capabilities") or {}
        result = {DC, SINE, BURST, AM}
        if declared.get("supports_arbitrary", False):
            result.add(ARBITRARY)
        if declared.get("supports_infinite_burst", False):
            result.add(INFINITE_BURST)
        return frozenset(result)
    if backend == BACKEND_MFLI:
        assert entry is not None
        registered = entry.get("capabilities") or {}
        options_source = device_capabilities if device_capabilities is not None else (
            registered if "options" in registered else None)
        if options_source is not None and "MOD" not in installed_lockin_options(options_source):
            return frozenset({DC, SINE})
        return frozenset({DC, SINE, MFMOD})
    return frozenset()


def describe_endpoint(entry: Mapping[str, Any] | None) -> str:
    """一行描述映射端点，用于预检与报错，如 ``DG4000 dg4e261300664 CH2``。"""
    if not entry:
        return "未映射"
    model = str(entry.get("model") or entry.get("instrument") or "未知设备")
    device = str(entry.get("device_library_id") or entry.get("resource") or entry.get("device_id") or "")
    head = f"{model} {device}".strip()
    if entry.get("instrument") == "signal_generator" and entry.get("channel") is not None:
        return f"{head} CH{int(entry['channel'])}"
    if entry.get("signal_output_idx") is not None:
        index = int(entry["signal_output_idx"])
        return f"{head} Signal Output {index + 1}（signal_output/{index}）"
    if entry.get("demod_idx") is not None:
        return f"{head} Demod {int(entry['demod_idx']) + 1}（demod/{int(entry['demod_idx'])}）"
    return head


def _fix_hint(key: str, entry: Mapping[str, Any] | None, missing: frozenset[str]) -> str:
    if not entry:
        return f"在设备映射中为 {key} 配置驱动端点（DG 通道或 MFLI Signal Output）"
    if MFMOD in missing and missing & _DG_ONLY:
        return "MF-MOD 与 DG 专有能力无法由同一端点提供，需拆分实验或改接线"
    if MFMOD in missing:
        return f"把 {key} 改接到带 MF-MOD 选件的 MFLI Signal Output 并更新映射"
    if endpoint_backend(entry) == BACKEND_DG:
        flags = [name for cap, name in ((ARBITRARY, "supports_arbitrary"),
                                        (INFINITE_BURST, "supports_infinite_burst")) if cap in missing]
        return (f"在设备库为该 DG 声明 {'、'.join(flags)}，或把 {key} 改接到具备该能力的 DG 通道并更新映射"
                if flags else f"把 {key} 改接到一台 DG 通道并更新映射")
    if endpoint_backend(entry) is None and not (missing - {DC, SINE}):
        return f"把 {key} 映射到 DG 通道或 MFLI Signal Output"
    return f"把 {key} 改接到一台 DG 通道并更新映射"


def capability_error(key: str, entry: Mapping[str, Any] | None, missing: Iterable[str]) -> str:
    """一句话说清：需要什么、当前映射接的是什么、改法。"""
    key = canonical_key(key)
    missing = frozenset(missing)
    wanted = "、".join(CAPABILITY_LABELS[item] for item in CAPABILITY_ORDER if item in missing)
    return (f"需要 {key} 提供{wanted}；当前 {key} → {describe_endpoint(entry)}，不支持；"
            f"改法：{_fix_hint(key, entry, missing)}")


def drive_requirement_errors(
    requirements: Mapping[str, Iterable[str]],
    mapping: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """按当前映射核对 ``{映射键: 能力}``，每个不满足的键给一句报错。"""
    errors: list[str] = []
    for key, needs in normalize_requirements(requirements).items():
        try:
            entry: Mapping[str, Any] | None = mapping_entry(mapping, key)
        except KeyError:
            entry = None
        if missing := needs - endpoint_capabilities(entry):
            errors.append(capability_error(key, entry, missing))
    return errors


def drive_limit_keys(key: str, entry: Mapping[str, Any]) -> tuple[str, ...]:
    """写该驱动须同时满足的限值键：映射键（本名），MFLI 另加端口键。"""
    canonical = canonical_key(key)
    if endpoint_backend(entry) != BACKEND_MFLI:
        return (canonical,)
    device = str(entry.get("device_library_id") or entry.get("device_id") or "").strip()
    if not device:
        raise ValueError(f"{canonical} 的锁相信号输出映射缺少 device_library_id，无法确定端口限值键")
    return canonical, f"{device}_signal_output_{int(entry['signal_output_idx'])}"


def sine_levels(amplitude_vpp: float, offset_v: float = 0.0) -> tuple[float, float, float, float]:
    """正弦输出端可能出现的全部电压点：0、offset、offset±Vpk。"""
    vpk = abs(float(amplitude_vpp)) / 2.0
    offset = float(offset_v)
    return 0.0, offset, offset + vpk, offset - vpk


def check_sine_limits(
    key: str,
    entry: Mapping[str, Any],
    amplitude_vpp: float,
    *,
    offset_v: float = 0.0,
    limits: dict[str, dict[str, Any]] | None = None,
) -> None:
    """写正弦前（或连接前预检）校验全部电压点；DG 后端另校验 Vpp 本身。"""
    keys = drive_limit_keys(key, entry)
    limits = limits or load_safety_limits()
    if endpoint_backend(entry) == BACKEND_DG:
        validate_safety_limits(keys, abs(float(amplitude_vpp)), limits)
    for value in sine_levels(amplitude_vpp, offset_v):
        validate_safety_limits(keys, value, limits)


def _finite(name: str, value: float) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name}={value} 必须是有限数值")
    return value


def _hardware_phase(base_deg: float, amplitude_vpp: float) -> float:
    """带符号幅度：负值在基础相位上加 180°。"""
    return (float(base_deg) + (180.0 if amplitude_vpp < 0 else 0.0)) % 360.0


def _phase_diff_deg(a: float, b: float) -> float:
    diff = (float(a) - float(b)) % 360.0
    return min(diff, 360.0 - diff)


def select_mfli_output_range(levels: Iterable[float]) -> float:
    """能完整容纳全部电压点的最小 MFLI 信号输出量程。"""
    peak = max(abs(float(value)) for value in levels)
    for option in MFLI_OUTPUT_RANGES_V:
        if peak <= option + 1e-12:
            return float(option)
    raise ValueError(f"输出峰值 {peak:g} V 超出 MFLI 信号输出最大 {MFLI_OUTPUT_RANGES_V[-1]:g} V 量程")


# ---------------------------------------------------------------------------
# 驱动协议与专用句柄
# ---------------------------------------------------------------------------


@runtime_checkable
class FieldDrive(Protocol):
    """线圈驱动的公共接口；两个后端行为一致，差异只在 ``require()`` 返回的专用句柄。"""

    mapping_key: str
    capabilities: frozenset[str]
    needs: frozenset[str]
    device: Any

    def safe_off(self) -> dict[str, Any]: ...
    def set_dc(self, volts: float) -> None: ...
    def start_sine(self, freq_hz: float, amplitude_vpp: float, *, offset_v: float = 0.0,
                   phase_deg: float = 0.0, output: bool = False,
                   oscillator: int | None = None, mixer: int | None = None) -> dict[str, Any]: ...
    def set_frequency(self, freq_hz: float) -> None: ...
    def set_amplitude(self, amplitude_vpp: float) -> None: ...
    def set_phase(self, phase_deg: float) -> None: ...
    def set_output(self, enabled: bool) -> None: ...
    def commanded(self) -> dict[str, Any]: ...
    def snapshot(self) -> dict[str, Any]: ...
    def require(self, capability: str) -> Any: ...


@dataclass(frozen=True, slots=True)
class MfliModHandle:
    """MF-MOD 子接口所需的设备与节点前缀；调制器写入前由调用方按 ``limit_keys`` 校验电平。"""

    device: Any
    device_id: str
    output_index: int
    sigout_path: str
    mod_path: str
    mapping_key: str
    limit_keys: tuple[str, ...]


class _DriveBase:
    backend = ""

    def __init__(self, key: str, entry: Mapping[str, Any], device: Any, *,
                 capabilities: frozenset[str], needs: frozenset[str], root: Path | None) -> None:
        self.mapping_key = canonical_key(key)
        self.entry = dict(entry)
        self.device = device
        self.capabilities = frozenset(capabilities)
        self.needs = frozenset(needs)
        self.root = root
        self.limit_keys = drive_limit_keys(key, entry)
        self.last_readback: dict[str, Any] = {}
        self._mode = "unknown"
        self._frequency_hz: float | None = None
        self._amplitude_vpp = 0.0
        self._offset_v = 0.0
        self._phase_deg = 0.0
        self._output: bool | None = None

    # -- 公共辅助 --
    def _limits(self) -> dict[str, dict[str, Any]]:
        return load_safety_limits(self.root)

    def _check_levels(self, *levels: float) -> None:
        limits = self._limits()
        for value in levels:
            validate_safety_limits(self.limit_keys, float(value), limits)

    def _check_sine(self, amplitude_vpp: float, offset_v: float) -> None:
        check_sine_limits(self.mapping_key, self.entry, amplitude_vpp, offset_v=offset_v, limits=self._limits())

    def _check_current(self) -> None:
        if self._mode == "sine":
            self._check_sine(self._amplitude_vpp, self._offset_v)
        elif self._mode == "dc":
            self._check_levels(0.0, self._offset_v)

    def _require_declared(self, capability: str) -> None:
        if capability not in CAPABILITIES:
            raise ValueError(f"未知驱动能力 {capability}；可选 {list(CAPABILITY_ORDER)}")
        if capability not in self.needs:
            raise FieldDriveError(
                f"{self.mapping_key} 未声明能力 {capability}；先在 resolve_drive(needs=...) 与 "
                "definition.drive_requirements 中声明再取用")
        if capability not in self.capabilities:
            raise FieldDriveError(capability_error(self.mapping_key, self.entry, {capability}))

    def _require_sine_mode(self, operation: str) -> None:
        self._require_declared(SINE)
        if self._mode != "sine":
            raise FieldDriveError(f"{self.mapping_key} 未处于正弦模式，{operation} 前先调用 start_sine()")

    def _check_output_allowed(self) -> None:
        if self._mode not in ("dc", "sine"):
            raise FieldDriveError(f"{self.mapping_key} 尚未写入电平，开输出前先 set_dc() 或 start_sine()")
        if self._mode == "sine" and self._amplitude_vpp == 0.0:
            raise FieldDriveError(f"{self.mapping_key} 正弦幅度为 0，开输出前先 set_amplitude() 设非零幅度")
        self._check_current()

    def _validate_zero(self) -> None:
        """按实验根目录的限值校验收尾归零（未登记的键由 ``validate_zero_write`` 记日志放行）。"""
        limits = self._limits()
        for key in self.limit_keys:
            validate_zero_write(key, limits)

    def _set_off_state(self) -> None:
        self._mode, self._amplitude_vpp, self._offset_v, self._output = "off", 0.0, 0.0, False

    def commanded(self) -> dict[str, Any]:
        """最近一次成功写入的命令状态；DG 没有回读，以它为准。"""
        return dict(mode=self._mode, frequency_hz=self._frequency_hz, amplitude_vpp=self._amplitude_vpp,
                    offset_v=self._offset_v, phase_deg=self._phase_deg, output=self._output)

    def _endpoint(self) -> dict[str, Any]:
        raise NotImplementedError

    def snapshot(self) -> dict[str, Any]:
        """可写入 experiment_config 的驱动快照：后端、设备、端点、线圈/回路、限值键与最后状态。"""
        return dict(
            mapping_key=self.mapping_key, backend=self.backend,
            model=self.entry.get("model"), device_library_id=self.entry.get("device_library_id"),
            device=self.entry.get("resource") or self.entry.get("device_id"),
            endpoint=self._endpoint(), label=self.entry.get("label"),
            coil=self.entry.get("coil"), loop=self.entry.get("loop"),
            capabilities=[item for item in CAPABILITY_ORDER if item in self.capabilities],
            needs=[item for item in CAPABILITY_ORDER if item in self.needs],
            safety_keys=list(self.limit_keys), commanded=self.commanded(),
            last_readback=dict(self.last_readback),
        )


class DgChannelDrive(_DriveBase):
    """DG4000/DG900 单个通道；所有命令显式带实际通道号，可与其他路由共用同一设备连接。"""

    backend = BACKEND_DG

    def __init__(self, key: str, entry: Mapping[str, Any], device: Any, **kwargs: Any) -> None:
        super().__init__(key, entry, device, **kwargs)
        self.channel = int(entry["channel"])

    def _endpoint(self) -> dict[str, Any]:
        return {"kind": "channel", "index": self.channel}

    def safe_off(self) -> dict[str, Any]:
        """关输出 → 关 Burst/调制 → DC 0 V → 关输出；逐项尝试，任一失败汇总后抛出。DG 不回读。"""
        device, channel = self.device, self.channel
        errors: list[str] = []

        for label, action in (
            ("关闭输出", lambda: device.set_output(False, channel=channel)),
            ("关闭 Burst", lambda: device.set_burst_state(False, channel=channel)),
            ("关闭调制", lambda: device.set_mod_state(False, channel=channel)),
            # 归零是安全态：限值读取或校验失败只记错，照常写 DC 0 V。
            ("归零限值校验", self._validate_zero),
            ("归零", lambda: device.setup_dc(0.0, channel=channel)),
            ("关闭输出", lambda: device.set_output(False, channel=channel)),
        ):
            try:
                action()
            except Exception as exc:  # noqa: BLE001 - 收尾逐项尝试，错误汇总后统一抛出
                errors.append(f"{label}: {exc}")
        if errors:
            raise FieldDriveError(f"{self.mapping_key} DG CH{channel} 收尾未通过：{'；'.join(errors)}")
        self._set_off_state()
        self.last_readback = dict(output=False, dc_v=0.0, source="commanded")
        return dict(backend=self.backend, mapping_key=self.mapping_key, **self.last_readback)

    def set_dc(self, volts: float) -> None:
        """写 DC 电平；非零开输出，严格零关输出（同 ``configure_fixed_dc_field``）。"""
        self._require_declared(DC)
        value = _finite("DC 电平", volts)
        self._check_levels(0.0, value)
        device, channel = self.device, self.channel
        device.set_burst_state(False, channel=channel)
        device.set_mod_state(False, channel=channel)
        device.setup_dc(value, channel=channel)
        device.set_output(value != 0.0, channel=channel)
        self._mode, self._amplitude_vpp, self._offset_v, self._output = "dc", 0.0, value, value != 0.0

    def start_sine(self, freq_hz: float, amplitude_vpp: float, *, offset_v: float = 0.0,
                   phase_deg: float = 0.0, output: bool = False,
                   oscillator: int | None = None, mixer: int | None = None) -> dict[str, Any]:
        """关 Burst/调制后写正弦，输出按 ``output`` 设置；``oscillator``、``mixer`` 只对 MFLI 有意义，DG 忽略。

        DG 不能输出 0 Vpp 正弦：零场用 ``safe_off()`` 或 ``set_output(False)``。
        """
        self._require_declared(SINE)
        frequency = _finite("频率", freq_hz)
        amplitude = _finite("幅度", amplitude_vpp)
        offset = _finite("偏置", offset_v)
        base_phase = _finite("相位", phase_deg)
        if frequency <= 0:
            raise ValueError(f"正弦频率必须为正：{frequency}")
        if amplitude == 0.0:
            raise ValueError("DG 正弦幅度不能为 0；零场用 safe_off() 或 set_output(False)")
        self._check_sine(amplitude, offset)
        device, channel = self.device, self.channel
        device.set_burst_state(False, channel=channel)
        device.set_mod_state(False, channel=channel)
        device.setup_sine(frequency, abs(amplitude), offset=offset,
                          phase=_hardware_phase(base_phase, amplitude), channel=channel)
        device.set_output(bool(output), channel=channel)
        self._mode, self._frequency_hz, self._amplitude_vpp = "sine", frequency, amplitude
        self._offset_v, self._phase_deg, self._output = offset, base_phase, bool(output)
        return self.commanded()

    def set_frequency(self, freq_hz: float) -> None:
        self._require_sine_mode("改频率")
        frequency = _finite("频率", freq_hz)
        if frequency <= 0:
            raise ValueError(f"正弦频率必须为正：{frequency}")
        self._check_current()
        self.device.set_frequency(frequency, channel=self.channel)
        self._frequency_hz = frequency

    def set_amplitude(self, amplitude_vpp: float) -> None:
        """带符号幅度：负值相位加 180°；0 无法作为 DG 正弦输出，改为关输出，之后须再 ``set_output(True)``。"""
        self._require_sine_mode("改幅度")
        amplitude = _finite("幅度", amplitude_vpp)
        if amplitude == 0.0:
            self.device.set_output(False, channel=self.channel)
            self._amplitude_vpp, self._output = 0.0, False
            return
        self._check_sine(amplitude, self._offset_v)
        self.device.set_phase_adjust(_hardware_phase(self._phase_deg, amplitude), channel=self.channel)
        self.device.set_amplitude(abs(amplitude), channel=self.channel)
        self._amplitude_vpp = amplitude

    def set_phase(self, phase_deg: float) -> None:
        """改基础相位，不动输出开关与幅度；幅度为负时硬件相位 = 基础相位 + 180°。"""
        self._require_sine_mode("改相位")
        phase = _finite("相位", phase_deg)
        self._check_current()
        self.device.set_phase_adjust(_hardware_phase(phase, self._amplitude_vpp), channel=self.channel)
        self._phase_deg = phase

    def set_output(self, enabled: bool) -> None:
        if enabled:
            self._check_output_allowed()
        self.device.set_output(bool(enabled), channel=self.channel)
        self._output = bool(enabled)

    def require(self, capability: str) -> Any:
        """dc/sine 返回驱动本身；其余返回 ``SignalGeneratorRoute``（设备、实际通道、映射键）。

        句柄直接调用驱动命令，绕过本层电平校验：调用方按现有写法自行 ``validate_safety_limit``。
        """
        self._require_declared(capability)
        if capability in (DC, SINE):
            return self
        return SignalGeneratorRoute(device=self.device, actual_channel=self.channel, mapping_key=self.mapping_key)


class MfliOutputDrive(_DriveBase):
    """MFLI 信号输出：offset 给直流，输出混频给普通正弦，MF-MOD 经 ``require("mfmod")`` 取用。

    输出混频按 ``BasicCarrier`` 写法：混频解调器 ``mixer`` 缺省为 1（``sigouts/N/amplitudes/1``、
    ``enables/1`` 与 ``demods/1``），与常用读出 ``demods/0`` 分开。驱动只写混频解调器的
    ``oscselect``/``harmonic``/``phaseshift``，不动其他解调器，所以混频解调器不能同时用作读出：
    读出若用 Demod 2，实验须经 ``mixer=`` 另选。无 MF-MD 时混频只能是 1、振荡器只能是 0；有 MF-MD 时
    混频与振荡器在 0–3 内任选。负幅度用混频解调器相位加 180° 表示（未核实 MFLI 是否接受负的
    ``amplitudes`` 值，故不用负值）。振荡器由实验经 ``oscillator=`` 传入，驱动层不分配；与读出共用
    同一振荡器时，``set_frequency`` 一次即同时改读出频率。
    """

    backend = BACKEND_MFLI

    def __init__(self, key: str, entry: Mapping[str, Any], device: Any, **kwargs: Any) -> None:
        super().__init__(key, entry, device, **kwargs)
        self.output_index = int(entry["signal_output_idx"])
        self.device_id = str(device.device_id)
        self._out = f"/{self.device_id}/sigouts/{self.output_index}/"
        self._mod = f"/{self.device_id}/mods/{_MFLI_MOD_IDX}/"
        self._oscillator: int | None = None
        self._mixer: int | None = None
        self._range_v: float | None = None
        # 缓存的命令状态与仪器一致（最近一次写入回读通过）；只在为真时才允许跳过重复写入。
        self._trusted = False

    def _endpoint(self) -> dict[str, Any]:
        return {"kind": "signal_output", "index": self.output_index}

    def snapshot(self) -> dict[str, Any]:
        return dict(super().snapshot(), oscillator=self._oscillator, output_mixer_idx=self._mixer,
                    range_v=self._range_v)

    # -- 节点辅助 --
    @property
    def _caps(self) -> Mapping[str, Any]:
        return getattr(self.device, "capabilities", None) or {}

    def _has_mod(self) -> bool:
        return "MOD" in installed_lockin_options(self._caps)

    def _all_mixers(self) -> tuple[int, ...]:
        demods = int(self._caps.get("demodulators", 1))
        return (1,) if demods == 1 else tuple(range(demods))

    def _mixer_for(self, oscillator: int, mixer: int | None) -> int:
        """核对振荡器与混频解调器索引；混频缺省为 1。"""
        demods = int(self._caps.get("demodulators", 1))
        oscillators = int(self._caps.get("oscillators", demods))
        chosen = _DEFAULT_MIXER if mixer is None else int(mixer)
        if demods == 1:
            if oscillator != 0:
                raise ValueError("无 MF-MD 的 MFLI 只有振荡器 0")
            if chosen != _DEFAULT_MIXER:
                raise ValueError(f"无 MF-MD 的 MFLI 只能用 Demod 2（mixer={_DEFAULT_MIXER}）作输出混频，收到 mixer={chosen}")
            return chosen
        if not 0 <= oscillator < oscillators:
            raise ValueError(f"MFLI 振荡器索引 {oscillator} 超出 0–{oscillators - 1}")
        if not 0 <= chosen < demods:
            raise ValueError(f"MFLI 混频解调器 {chosen} 超出 0–{demods - 1}")
        return chosen

    def _osc(self) -> str:
        return f"/{self.device_id}/oscs/{self._oscillator}/freq"

    def _demod(self) -> str:
        return f"/{self.device_id}/demods/{self._mixer}/"

    def _switch_off(self) -> None:
        self.device.set_int(self._out + "on", 0)
        self.device.sync()
        if int(self.device.get_int(self._out + "on")) != 0:
            raise FieldDriveError(f"{self.mapping_key} MFLI Signal Output 未回读为 OFF，禁止写电平")

    @contextmanager
    def _guard(self) -> Iterator[None]:
        """写入与回读期间任何异常都先关输出再上抛（同 ``BasicCarrier._guard``），之后不再信任缓存状态。"""
        try:
            yield
        except BaseException:
            self._trusted = False
            try:
                self._switch_off()
            except Exception as exc:  # noqa: BLE001 - 原异常优先上抛；关断失败记入回读并把输出记为未知
                self._output = None
                self.last_readback = dict(self.last_readback, switch_off_error=str(exc))
            else:
                self._output = False
            raise

    def _require_plain_output(self) -> None:
        flags = {name: int(self.device.get_int(self._out + name)) for name in ("add", "diff", "imp50")}
        if any(flags.values()):
            raise FieldDriveError(f"{self.mapping_key} MFLI 信号输出要求关闭 Add、差分与 50 Ω：{flags}")

    def _disable_mixers(self) -> None:
        for mixer in self._all_mixers():
            self.device.set_int(self._out + f"enables/{mixer}", 0)
        if self._has_mod():
            self.device.set_int(self._mod + "enable", 0)

    def _readback(self) -> dict[str, Any]:
        d, out = self.device, self._out
        d.sync()
        got: dict[str, Any] = dict(
            output=bool(d.get_int(out + "on")), add=int(d.get_int(out + "add")),
            diff=int(d.get_int(out + "diff")), imp50=int(d.get_int(out + "imp50")),
            autorange=int(d.get_int(out + "autorange")), range_v=float(d.get_double(out + "range")),
            offset_v=float(d.get_double(out + "offset")),
            enables={mixer: int(d.get_int(out + f"enables/{mixer}")) for mixer in self._all_mixers()},
        )
        if self._has_mod():
            got["mod_enable"] = int(d.get_int(self._mod + "enable"))
        if self._mode == "sine":
            got.update(
                carrier_vpk=float(d.get_double(out + f"amplitudes/{self._mixer}")),
                carrier_osc=int(d.get_int(self._demod() + "oscselect")),
                harmonic=int(d.get_int(self._demod() + "harmonic")),
                phase_deg=float(d.get_double(self._demod() + "phaseshift")),
                frequency_hz=float(d.get_double(self._osc())),
            )
        return got

    def _verify(self, output: bool) -> dict[str, Any]:
        """写后回读：输出开关、量程、偏置、混频与频率逐项核对，回读电平也按限值复核。

        只在 :meth:`_guard` 内调用：不符即抛错，由 guard 关输出。
        """
        got = self._readback()
        self.last_readback = got
        expected_range = self._range_v or 0.0
        common = (
            got["output"] is bool(output) and not (got["add"] or got["diff"] or got["imp50"] or got["autorange"])
            and math.isclose(got["range_v"], expected_range, rel_tol=1e-6)
            and math.isclose(got["offset_v"], self._offset_v, abs_tol=_OFFSET_TOL_V)
            and not got.get("mod_enable", 0)
        )
        if self._mode == "sine":
            vpk = abs(self._amplitude_vpp) / 2.0
            amplitude_tol = 1e-4 if expected_range >= 10.0 else 1e-5
            valid = (
                common
                and all(value == (1 if mixer == self._mixer and vpk > 0 else 0)
                        for mixer, value in got["enables"].items())
                and math.isclose(got["carrier_vpk"], vpk, rel_tol=0, abs_tol=amplitude_tol)
                and got["carrier_osc"] == self._oscillator and got["harmonic"] == 1
                and math.isclose(got["frequency_hz"], float(self._frequency_hz or 0.0), rel_tol=_FREQ_REL_TOL)
                # 幅度为 0 时相位不影响输出，不核对。
                and (vpk == 0 or _phase_diff_deg(
                    got["phase_deg"], _hardware_phase(self._phase_deg, self._amplitude_vpp)) <= _PHASE_TOL_DEG)
            )
            self._check_sine(2.0 * got["carrier_vpk"], got["offset_v"])
        else:
            valid = common and not any(got["enables"].values())
            self._check_levels(0.0, got["offset_v"])
        if not valid:
            raise FieldDriveError(f"{self.mapping_key} MFLI 信号输出写入回读不符：{got}")
        self._output = bool(output)
        self._trusted = True
        return got

    # -- 公共接口 --
    def safe_off(self) -> dict[str, Any]:
        """先关输出并回读，再把混频幅度、偏置（及 MF-MOD）归零，逐项回读；任一失败汇总后抛出。"""
        d, out = self.device, self._out
        errors: list[str] = []
        record: dict[str, Any] = {}
        mixers = self._all_mixers()
        # 关输出、归零校验、归零写入各自独立尝试：前一步失败也照常把幅度与偏置归零（归零是安全态）。
        for label, action in (("关闭输出", self._switch_off), ("归零限值校验", self._validate_zero)):
            try:
                action()
            except Exception as exc:  # noqa: BLE001 - 收尾逐项尝试，错误汇总后统一抛出
                errors.append(f"{label}: {exc}")
        try:
            for mixer in mixers:
                d.set_double(out + f"amplitudes/{mixer}", 0.0)
                d.set_int(out + f"enables/{mixer}", 0)
            if self._has_mod():
                d.set_int(self._mod + "sidebands/0/enable", 0)
                d.set_int(self._mod + "sidebands/1/enable", 0)
                d.set_double(self._mod + "carrier/amplitude", 0.0)
                d.set_int(self._mod + "output", 0)
                d.set_int(self._mod + "enable", 0)
            d.set_double(out + "offset", 0.0)
            record["offset_commanded_v"] = 0.0
        except Exception as exc:  # noqa: BLE001 - 收尾逐项尝试，错误汇总后统一抛出
            errors.append(f"收尾命令: {exc}")
        finally:
            for node in ("on", *(f"enables/{mixer}" for mixer in mixers)):
                try:
                    d.set_int(out + node, 0)
                except Exception as exc:  # noqa: BLE001 - 同上
                    errors.append(f"最终关闭 {node}: {exc}")
            try:
                d.sync()
            except Exception as exc:  # noqa: BLE001 - 同上
                errors.append(f"sync: {exc}")
        checks: list[tuple[str, Any, Any]] = [
            ("output", lambda: bool(d.get_int(out + "on")), lambda value: value is False),
            ("offset_v", lambda: float(d.get_double(out + "offset")),
             lambda value: math.isclose(value, 0.0, abs_tol=_OFFSET_TOL_V)),
        ]
        for mixer in mixers:
            checks.append((f"enable_{mixer}", lambda m=mixer: int(d.get_int(out + f"enables/{m}")),
                           lambda value: value == 0))
            checks.append((f"amplitude_{mixer}_vpk", lambda m=mixer: float(d.get_double(out + f"amplitudes/{m}")),
                           lambda value: math.isclose(value, 0.0, abs_tol=1e-5)))
        if self._has_mod():
            checks.append(("mod_enable", lambda: int(d.get_int(self._mod + "enable")), lambda value: value == 0))
            checks.append(("mod_carrier_vpk", lambda: float(d.get_double(self._mod + "carrier/amplitude")),
                           lambda value: math.isclose(value, 0.0, abs_tol=1e-5)))
        for field, query, expected in checks:
            try:
                value = record[field] = query()
                if not expected(value):
                    errors.append(f"{field} 回读不符: {value!r}")
            except Exception as exc:  # noqa: BLE001 - 逐项回读，错误汇总后统一抛出
                errors.append(f"{field} 回读异常: {exc}")
        if errors:
            record["errors"] = errors
            self.last_readback = record
            self._trusted = False
            raise FieldDriveError(f"{self.mapping_key} MFLI 信号输出收尾未通过：{'；'.join(errors)}")
        self._set_off_state()
        self._trusted = True
        self.last_readback = record
        return dict(backend=self.backend, mapping_key=self.mapping_key, **record)

    def set_dc(self, volts: float) -> None:
        """offset 给直流、关全部混频；非零开输出，严格零关输出。"""
        self._require_declared(DC)
        value = _finite("DC 电平", volts)
        self._check_levels(0.0, value)
        range_v = select_mfli_output_range((0.0, value))
        d, out = self.device, self._out
        with self._guard():
            self._switch_off()
            self._require_plain_output()
            self._disable_mixers()
            d.set_int(out + "autorange", 0)
            d.set_double(out + "range", range_v)
            d.set_double(out + "offset", value)
            self._mode, self._amplitude_vpp, self._offset_v, self._range_v = "dc", 0.0, value, range_v
            self._verify(False)
            if value != 0.0:
                d.set_int(out + "on", 1)
                self._verify(True)

    def start_sine(self, freq_hz: float, amplitude_vpp: float, *, offset_v: float = 0.0,
                   phase_deg: float = 0.0, output: bool = False,
                   oscillator: int | None = None, mixer: int | None = None) -> dict[str, Any]:
        """关输出后写量程、偏置、振荡器频率与混频，回读核对；``output=True`` 时再开输出并回读。

        ``mixer`` 为输出混频解调器索引，缺省 1；不得与实验的读出解调器相同（见类说明）。
        """
        self._require_declared(SINE)
        if oscillator is None:
            raise ValueError("MFLI 普通正弦须由实验经 oscillator= 指定振荡器（驱动层不分配）")
        frequency = _finite("频率", freq_hz)
        amplitude = _finite("幅度", amplitude_vpp)
        offset = _finite("偏置", offset_v)
        base_phase = _finite("相位", phase_deg)
        max_hz = float(self._caps.get("max_frequency_hz", 500e3))
        if not 0 < frequency <= max_hz:
            raise ValueError(f"MFLI 正弦频率 {frequency} 超出 (0, {max_hz:g}] Hz")
        if amplitude == 0.0:
            raise ValueError("正弦幅度不能为 0；零场用 safe_off() 或 set_output(False)")
        self._check_sine(amplitude, offset)
        levels = sine_levels(amplitude, offset)
        range_v = select_mfli_output_range(levels)
        mixer = self._mixer_for(int(oscillator), mixer)
        d, out = self.device, self._out
        with self._guard():
            self._switch_off()
            self._require_plain_output()
            self._disable_mixers()
            self._mode, self._oscillator, self._mixer, self._range_v = "sine", int(oscillator), mixer, range_v
            self._frequency_hz, self._amplitude_vpp = frequency, amplitude
            self._offset_v, self._phase_deg = offset, base_phase
            d.set_int(out + "autorange", 0)
            d.set_double(out + "range", range_v)
            d.set_double(out + "offset", offset)
            d.set_double(self._osc(), frequency)
            d.set_int(self._demod() + "oscselect", int(oscillator))
            d.set_int(self._demod() + "harmonic", 1)
            d.set_double(self._demod() + "phaseshift", _hardware_phase(base_phase, amplitude))
            d.set_double(out + f"amplitudes/{mixer}", abs(amplitude) / 2.0)
            d.set_int(out + f"enables/{mixer}", 1)
            self._verify(False)
            if output:
                d.set_int(out + "on", 1)
                self._verify(True)
        return self.commanded()

    def set_frequency(self, freq_hz: float) -> None:
        """改振荡器频率；与读出共用该振荡器时读出频率一并改变。"""
        self._require_sine_mode("改频率")
        frequency = _finite("频率", freq_hz)
        max_hz = float(self._caps.get("max_frequency_hz", 500e3))
        if not 0 < frequency <= max_hz:
            raise ValueError(f"MFLI 正弦频率 {frequency} 超出 (0, {max_hz:g}] Hz")
        self._check_current()
        with self._guard():
            self.device.set_double(self._osc(), frequency)
            self._frequency_hz = frequency
            self._verify(bool(self._output))

    def set_amplitude(self, amplitude_vpp: float) -> None:
        """带符号幅度：负值相位加 180°。0 关输出并把混频幅度归零，之后须再 ``set_output(True)``。

        幅度未变且上次写入回读通过时不写入（MFLI 每次写入都要回读，扫描逐点重复设置时省去往返）。
        """
        self._require_sine_mode("改幅度")
        amplitude = _finite("幅度", amplitude_vpp)
        d, out = self.device, self._out
        if amplitude == 0.0:
            with self._guard():
                self._switch_off()
                d.set_double(out + f"amplitudes/{self._mixer}", 0.0)
                d.set_int(out + f"enables/{self._mixer}", 0)
                self._amplitude_vpp = 0.0
                self._verify(False)
            return
        if amplitude == self._amplitude_vpp and self._trusted:
            return
        self._check_sine(amplitude, self._offset_v)
        range_v = select_mfli_output_range(sine_levels(amplitude, self._offset_v))
        widen = range_v > (self._range_v or 0.0)
        with self._guard():
            if widen:
                d.set_double(out + "range", range_v)
            d.set_double(self._demod() + "phaseshift", _hardware_phase(self._phase_deg, amplitude))
            d.set_double(out + f"amplitudes/{self._mixer}", abs(amplitude) / 2.0)
            if not widen and range_v != self._range_v:
                d.set_double(out + "range", range_v)
            d.set_int(out + f"enables/{self._mixer}", 1)
            self._amplitude_vpp, self._range_v = amplitude, range_v
            self._verify(bool(self._output))

    def set_phase(self, phase_deg: float) -> None:
        """改基础相位（写混频解调器 phaseshift），不动输出开关与幅度；幅度为负时硬件相位 = 基础相位 + 180°。

        幅度为 0 时只记基础相位、不写入，下次 ``set_amplitude`` 设非零幅度时一并写出。
        """
        self._require_sine_mode("改相位")
        phase = _finite("相位", phase_deg)
        self._check_current()
        if self._amplitude_vpp == 0.0:
            self._phase_deg = phase
            return
        with self._guard():
            self._phase_deg = phase
            self.device.set_double(self._demod() + "phaseshift", _hardware_phase(phase, self._amplitude_vpp))
            self._verify(bool(self._output))

    def set_output(self, enabled: bool) -> None:
        """开关信号输出并回读。

        关输出一律写入并回读，不看缓存；开输出仅在缓存可信且已开时跳过，回读不符先关输出再抛错。
        """
        if not enabled:
            with self._guard():
                self._switch_off()
                if self._mode in ("dc", "sine"):
                    self._verify(False)
                self._output = False
            return
        self._check_output_allowed()
        if self._output is True and self._trusted:
            return
        with self._guard():
            self.device.set_int(self._out + "on", 1)
            self._verify(True)

    def require(self, capability: str) -> Any:
        """dc/sine 返回驱动本身；mfmod 核对实机 MF-MOD 选件后返回 :class:`MfliModHandle`。"""
        self._require_declared(capability)
        if capability in (DC, SINE):
            return self
        if not self._has_mod():
            raise FieldDriveError(f"{self.mapping_key} 所在 MFLI 缺少 MF-MOD 选件，无法取用 mfmod")
        return MfliModHandle(device=self.device, device_id=self.device_id, output_index=self.output_index,
                             sigout_path=self._out.rstrip("/"), mod_path=self._mod.rstrip("/"),
                             mapping_key=self.mapping_key, limit_keys=self.limit_keys)


# ---------------------------------------------------------------------------
# 解析与连接
# ---------------------------------------------------------------------------


def _connected_candidates(session: DeviceSession | None, devices: Mapping[str, Any] | None) -> list[Any]:
    """已连接的物理设备：会话连接顺序在前，其次是 ``devices`` 中的设备（路由代理展开为实际设备）。"""
    result: list[Any] = []
    seen: set[int] = set()

    def add(device: Any) -> None:
        if device is not None and id(device) not in seen:
            seen.add(id(device))
            result.append(device)

    if session is not None:
        for device in session.unique_devices():
            add(device)
    for value in (devices or {}).values():
        if isinstance(value, RoutedSignalGenerator):
            for route in value.iter_physical_routes():
                add(route.device)
        else:
            add(value)
    return result


def _connect_signal_generator(key: str, entry: Mapping[str, Any], session: DeviceSession | None,
                              devices: Mapping[str, Any] | None) -> Any:
    resource = str(entry.get("resource") or "").strip()
    if not resource:
        raise ValueError(f"{key} 缺少信号源 resource")
    for device in _connected_candidates(session, devices):
        if getattr(device, "resource_string", None) == resource:
            return device
    if session is None:
        raise DriveNotConnected(f"{key} 所需信号源 {resource} 未连接，且未提供 DeviceSession")
    # 会话按 resource 去重：与 connect_signal_generator_routes 用同一键，同一台 DG 只连一次。
    return session.connect(f"drive:{key}", resource, lambda: create_signal_generator(entry))


def _connect_lockin(key: str, entry: Mapping[str, Any], session: DeviceSession | None,
                    devices: Mapping[str, Any] | None) -> Any:
    device_id = str(entry.get("device_id") or "").strip().lower()
    model = str(entry.get("model") or "").upper()
    for device in _connected_candidates(session, devices):
        candidate_id, candidate_model = getattr(device, "device_id", None), getattr(device, "model", None)
        if (isinstance(candidate_id, str) and candidate_id.lower() == device_id
                and isinstance(candidate_model, str) and candidate_model.upper() == model):
            return device
    if session is None:
        raise DriveNotConnected(f"{key} 所需锁相 {model} {device_id} 未连接，且未提供 DeviceSession")
    # 与实验连读出锁相同一个键（lockin_resource）：驱动先连时，实验随后连读出直接复用。
    return session.connect(f"drive:{key}", lockin_resource(entry), lambda: create_lockin(entry))


def resolve_drive(
    key: str,
    *,
    mapping: Mapping[str, Mapping[str, Any]],
    needs: Iterable[str],
    session: DeviceSession | None = None,
    devices: Mapping[str, Any] | None = None,
    root: Path | None = None,
) -> FieldDrive:
    """按当前映射把物理量键解析成驱动，能力不满足即抛 ValueError。

    - ``key`` 可用别名（``rf_coil`` → ``Y_magnetic_field``），驱动的 ``mapping_key`` 与限值键一律用本名。
    - 同一台物理设备只连一次：先在 ``session.unique_devices()`` 与 ``devices``（路由代理展开）里找已连接的
      设备——DG 按 ``resource_string``，锁相按型号与 ``device_id``——找到即复用（如 Y 在 MFLI 输出、
      读出用同一台 MFLI 时复用 ``ctx.devices["hf2"]``）；找不到再经 ``session.connect`` 用
      ``create_signal_generator`` / ``create_lockin`` 新连，两者都没有时抛错。
    - MFLI 连接后按实机选件复核能力（mfmod 需 MF-MOD）。
    - ``root`` 决定写入时读取哪份 ``params/safety_limits.yaml``，缺省按当前目录定位项目根。
    """
    canonical = canonical_key(key)
    try:
        entry = mapping_entry(mapping, key)
    except KeyError:
        raise ValueError(f"缺少物理量映射：{canonical}") from None
    backend = endpoint_backend(entry)
    if backend is None:
        raise ValueError(f"{canonical} → {describe_endpoint(entry)}，驱动层不支持该端点；"
                         f"改法：把 {canonical} 映射到 DG 通道或 MFLI Signal Output")
    needs = normalize_needs(needs)
    offline = endpoint_capabilities(entry)
    if missing := needs - offline:
        raise ValueError(capability_error(canonical, entry, missing))
    if backend == BACKEND_DG:
        device = _connect_signal_generator(canonical, entry, session, devices)
        return DgChannelDrive(canonical, entry, device, capabilities=offline, needs=needs, root=root)
    device = _connect_lockin(canonical, entry, session, devices)
    connected = endpoint_capabilities(entry, device_capabilities=getattr(device, "capabilities", None))
    if missing := needs - connected:
        raise ValueError(capability_error(canonical, entry, missing) + "（按连接后回读的实机选件判定）")
    return MfliOutputDrive(canonical, entry, device, capabilities=connected, needs=needs, root=root)
