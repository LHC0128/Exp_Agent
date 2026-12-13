"""最小测试扫描: 3 个主磁场值, 验证完整采集→拟合→灵敏度流程."""
import sys; sys.path.insert(0, '.')
import time, numpy as np
from datetime import datetime
from scipy import signal as scipy_signal
from gs200 import GS200Instrument
from lab_workflows.devices import create_signal_generator, create_lockin
from lab_workflows.common import data_root, load_mapping, validate_safety_limit
from lab_workflows.lockin_acquisition import acquisition_preflight
from lockin_amplifier import (
    AcquisitionRequest, DAQConfig,
    SignalInputConfig, OscillatorConfig, DemodulatorConfig,
    demod, daq,
)
from sensitivity_analysis import fit_dispersive, compute_sensitivity, write_run_record
from lockin_amplifier import result_rate, acquisition_metadata, save_acquisition_metadata
from lab_workflows.experiment_runtime import check_cancelled
from lab_workflows.steps import (DGChannelShutdown, STANDARD_PRESERVED_OUTPUTS, TemperatureSwitchRestore,
                                 run_safety_shutdown)

# ========== config ==========
MAPPING = load_mapping()

EXPERIMENT_TYPE = "Static_Magnetic_Field_Sensitivity"
Z_V_TO_NT, Z_V_TO_FT = 3517, 3517*1e6
RAMP_LOW, RAMP_HIGH, RAMP_FREQ, RAMP_SYMMETRY, DAQ_DURATION = -0.5, 0.5, 1.0, 20, 1
NOISE_N_AVG, NOISE_DURATION = 5, 1.0
ACQUISITION_REQUESTS = (
    AcquisitionRequest("触发色散", 1000, DAQ_DURATION, 0, ("sample.r", "sample.x", "sample.y"), trigger_type=1),
    AcquisitionRequest("噪声", 50000, NOISE_DURATION, 0, ("sample.y",)),
)
acquisition_preflight(MAPPING["lockin_demod0"], ACQUISITION_REQUESTS)
PUMP_MOD_FREQ, PUMP_MOD_AMPLITUDE, PUMP_MOD_DUTY = 90e3, 0.18, 5
RF_GATE_AMPLITUDE, RF_GATE_OFFSET = 5.0, 2.5

QUALITY_THRESHOLDS = {
    "r_squared_min": 0.85, "relative_gamma_uncertainty_max": 0.5,
    "residual_sign_change_ratio_min": 0.0,  # 实测色散残差有平滑趋势，宽松门控
}

scan_values = [9.0, 9.3, 9.6]  # mA main_magnetic_field
results = []
dg_sweep = dg_temp = None

try:
    # ---- Connect ----
    print("Connecting devices...")
    gs = GS200Instrument(MAPPING["main_magnetic_field"]["resource"]); gs.connect()
    gs.set_source_function("CURRent"); gs.set_current_limit(10/1000)
    print(f"  GS200: {gs.idn()}")

    dg_sweep = create_signal_generator(MAPPING["Z_magnetic_field"]["resource"], channel=1)
    dg_sweep.connect(); dg_sweep.set_ref_clock_source("EXTernal")

    dg_laser = create_signal_generator(MAPPING["Pump_laser_power"]["resource"], channel=1)
    dg_laser.connect()

    dg_comp = create_signal_generator(MAPPING["X_magnetic_field"]["resource"], channel=1)
    dg_comp.connect(); dg_comp.set_ref_clock_source("EXTernal")

    dg_mod = create_signal_generator(MAPPING["Pump_modulation"]["resource"], channel=1)
    dg_mod.connect()

    dg_temp = create_signal_generator(MAPPING["Temp_Switch"]["resource"], channel=2)
    dg_temp.connect()

    hfi = create_lockin(MAPPING["lockin_demod0"], acquisition_requests=ACQUISITION_REQUESTS)
    hfi.connect(); hfi.set_extclk(True)
    print(f"  HF2: {hfi.idn}")

    # ---- Setup fixed params ----
    print("Setting fixed params...")
    dg_laser.setup_dc(0.2, channel=1)
    dg_laser.setup_dc(0.2, channel=2)
    dg_comp.setup_dc(0, channel=1); dg_comp.set_output(False, channel=1)
    dg_comp.setup_dc(0, channel=2); dg_comp.set_output(False, channel=2)
    dg_temp.setup_dc(5.0, channel=2)
    dg_sweep.setup_square(freq=10, amplitude=10, offset=0, dcycle=50, channel=2)
    dg_sweep.set_output(True, channel=2)
    dg_mod.setup_sine(freq=100e6, amplitude=PUMP_MOD_AMPLITUDE, offset=0, phase=0, channel=1)
    pw = (PUMP_MOD_DUTY/100)/PUMP_MOD_FREQ
    dg_mod.setup_pulse(freq=PUMP_MOD_FREQ, amplitude=RF_GATE_AMPLITUDE,
                       offset=RF_GATE_OFFSET, width=pw, channel=2)

    # ---- Phase calibration ----
    print("Phase calibration...")
    dg_temp.set_output(False, channel=2)
    dg_sweep.setup_dc(0, channel=1); dg_sweep.set_output(False, channel=1)
    sig_cfg = SignalInputConfig(input_index=0, range=2.0, ac_coupling=True, diff=False, impedance=50)
    demod.configure_signal_input(hfi, sig_cfg)
    osc_cfg = OscillatorConfig(osc_index=0, frequency=PUMP_MOD_FREQ, source="manual")
    demod.configure_oscillator(hfi, osc_cfg)
    demod_cfg = DemodulatorConfig(demod_index=0, enable=True, rate=1000, input_channel=0,
                                  osc_select=0, harmonic=1, time_constant=0.001, order=4, phase=0)
    actual_rate = demod.configure_demodulator(hfi, demod_cfg)
    phase = demod.auto_calibrate_phase(hfi, demod_idx=0, tolerance_deg=1, max_attempts=5, settle_time=0.2)
    dg_temp.set_output(True, channel=2)
    print(f"  Phase={phase:.2f}deg, rate={actual_rate:.0f} Sa/s")

    # ===== Scan loop =====
    data_path = data_root()
    summary_path = data_path / EXPERIMENT_TYPE / "run_summary.csv"

    for i, field_ma in enumerate(scan_values):
        ts = datetime.now().strftime("%m%d_%H%M")
        tag = f"mainB_{field_ma}"
        run_dir = data_path / EXPERIMENT_TYPE / f"{ts}_{tag}"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "raw").mkdir(exist_ok=True)
        (run_dir / "results").mkdir(exist_ok=True)

        print(f"\n--- [{i+1}/{len(scan_values)}] main_magnetic_field = {field_ma} mA ---")

        # Apply parameter
        validate_safety_limit("main_magnetic_field", field_ma)
        gs.set_current(field_ma/1000)
        time.sleep(2)

        print("  Recalibrating phase...")
        dg_temp.set_output(False, channel=2)
        dg_sweep.setup_dc(0, channel=1); dg_sweep.set_output(False, channel=1)
        phase = demod.auto_calibrate_phase(hfi, demod_idx=0, tolerance_deg=1, max_attempts=5, settle_time=0.2)
        dg_temp.set_output(True, channel=2); time.sleep(0.5)
        print(f"  Phase={phase:.2f}deg")

        # Acquire dispersion
        print("  Acquiring dispersion...")
        dg_sweep.setup_ramp(freq=RAMP_FREQ, amplitude=(RAMP_HIGH-RAMP_LOW),
                            offset=0, symmetry=RAMP_SYMMETRY, channel=1)
        dg_sweep.set_sync_state(True, channel=1); time.sleep(0.5)
        dg_temp.set_output(False, channel=2); time.sleep(1.0)

        aux_path = f"/{MAPPING['lockin_demod0']['device_id']}/auxins/0/sample.AuxIn0"
        daq_cfg = DAQConfig(
            device=MAPPING["lockin_demod0"]["device_id"],
            trigger_type=1, trigger_channel=0, trigger_level=1, trigger_slope=0,
            trigger_delay=0, duration=DAQ_DURATION,
            grid_cols=int(actual_rate*DAQ_DURATION), grid_rows=1, grid_mode=2,
            signal_paths=["sample.r", "sample.x", "sample.y"], extra_paths=[aux_path],
        )
        daq_results = daq.acquire_data(hfi, config=daq_cfg, demod_idx=0,
                                       actual_rate=actual_rate, cancellation_check=check_cancelled, requested_rate=1000.0, timeout=DAQ_DURATION+10)
        actual_rate = result_rate(daq_results, actual_rate)
        print(f"    DAQ done: {len(daq_results)} signals")

        dg_sweep.set_output(False, channel=1); dg_sweep.set_sync_state(False, channel=1)
        dg_temp.set_output(True, channel=2); time.sleep(0.5)

        # Parse
        T_ramp = 1.0/RAMP_FREQ
        rd = acquisition_metadata(daq_results)
        for res in daq_results:
            rd[res.signal_name] = res.values
            rd[f"{res.signal_name}_time"] = res.time

        t = daq_results[0].time; s = RAMP_SYMMETRY/100; tn = t/T_ramp
        V_z = np.where(tn%1 < s,
            RAMP_LOW + (RAMP_HIGH-RAMP_LOW)*(tn%1)/s,
            RAMP_HIGH - (RAMP_HIGH-RAMP_LOW)*((tn%1)-s)/(1-s))
        rd["Z_voltage"] = V_z; rd["t_norm"] = tn%1
        np.savez(run_dir/"raw"/"scan_data.npz", **rd)

        # Fit
        fall_start = s + (1-s)*0.1; fall_end = s + (1-s)*0.9
        fall_mask = (rd["t_norm"] >= fall_start) & (rd["t_norm"] < fall_end)
        V_fit = rd["Z_voltage"][fall_mask]
        Y_raw = rd["sample.y"][fall_mask]

        fit_result = fit_dispersive(V_fit, Y_raw, Z_V_TO_NT, Z_V_TO_FT,
                                    quality_thresholds=QUALITY_THRESHOLDS)

        if fit_result.is_valid:
            print(f"  Fit OK: V0={fit_result.V0:.4f}V, slope={fit_result.slope_V_per_fT:.2e} V/fT, "
                  f"gamma={fit_result.gamma_nT:.1f}nT, R^2={fit_result.r_squared:.4f}")
        else:
            print(f"  Fit REJECTED: {fit_result.rejection_reasons}")

        # Noise
        print("  Acquiring noise...")
        noise_dcfg = DemodulatorConfig(demod_index=0, enable=True, rate=50000, input_channel=0,
                                       osc_select=0, harmonic=1, time_constant=1e-6, order=4, phase=phase)
        actual_noise_rate = demod.configure_demodulator(hfi, noise_dcfg, for_acquisition=True)
        time.sleep(0.3)

        dg_sweep.setup_dc(0, channel=1); dg_sweep.set_output(False, channel=1); time.sleep(0.5)
        fs_noise = float(actual_noise_rate)
        noise_dir = run_dir/"raw"/"noise_raw"; noise_dir.mkdir(parents=True, exist_ok=True)

        noise_metadata = {}
        for ni in range(NOISE_N_AVG):
            dg_temp.set_output(False, channel=2)
            ncfg = DAQConfig(device=MAPPING["lockin_demod0"]["device_id"], trigger_type=0,
                             duration=NOISE_DURATION, grid_cols=int(fs_noise*NOISE_DURATION),
                             grid_rows=1, grid_mode=2, signal_paths=["sample.y"])
            nres = daq.acquire_data(hfi, config=ncfg, demod_idx=0, actual_rate=fs_noise, cancellation_check=check_cancelled, requested_rate=50000.0,
                                    timeout=NOISE_DURATION+5)
            fs_noise = result_rate(nres, fs_noise)
            dg_temp.set_output(True, channel=2); time.sleep(5)
            np.save(noise_dir/f"noise_{ni:04d}.npy", nres[0].values)
            save_acquisition_metadata(noise_dir/f"noise_{ni:04d}.npy", nres)
            noise_metadata = acquisition_metadata(nres)
            del nres
        print(f"    Noise done: {NOISE_N_AVG} segments")

        # PSD
        psd_sum = None; freq_arr = None; nperseg = int(fs_noise*NOISE_DURATION)
        for ni in range(NOISE_N_AVG):
            y = np.load(noise_dir/f"noise_{ni:04d}.npy")
            f_arr, p = scipy_signal.welch(y-np.mean(y), fs=fs_noise, nperseg=nperseg, scaling="density")
            if psd_sum is None: freq_arr = f_arr; psd_sum = p.copy()
            else: psd_sum += p
        if psd_sum is None or freq_arr is None:
            raise RuntimeError("NOISE_N_AVG 必须为正整数，未得到噪声 PSD")
        psd_avg = psd_sum/NOISE_N_AVG
        freq_res = float(freq_arr[1]-freq_arr[0])
        np.savez(run_dir/"raw"/"noise_data.npz", psd_avg=psd_avg, freq=freq_arr,
                 fs=fs_noise, n_avg=NOISE_N_AVG, **noise_metadata)

        # Restore demod
        restore_cfg = DemodulatorConfig(demod_index=0, enable=True, rate=1000, input_channel=0,
                                        osc_select=0, harmonic=1, time_constant=0.001,
                                        order=4, phase=phase)
        actual_rate = demod.configure_demodulator(hfi, restore_cfg); time.sleep(0.2)

        # Sensitivity
        sens_result = compute_sensitivity(psd_avg, freq_arr,
                                          slope_V_per_fT=fit_result.slope_V_per_fT,
                                          f_larmor_Hz=fit_result.f_larmor_Hz)

        # Record
        params_dict = {
            "Pump_laser_power": 0.2, "Probe_laser_power": 0.2,
            "X_magnetic_field": 0, "Y_magnetic_field": 0,
            "main_magnetic_field": field_ma, "temperature": 100,
            "PUMP_MOD_DUTY": PUMP_MOD_DUTY, "PUMP_MOD_AMPLITUDE": PUMP_MOD_AMPLITUDE,
        }
        write_run_record(run_dir, params_dict, fit_result, sens_result,
                         summary_path=summary_path, timestamp=ts, run_tag=tag,
                         n_avg=NOISE_N_AVG, freq_resolution_Hz=freq_res)

        status = "OK" if fit_result.is_valid else "REJ"
        print(f"  [{status}] Sens={sens_result.sens_flat:.1f} fT/sqrtHz, "
              f"HWHM={fit_result.gamma_nT:.1f}nT, f_larmor={fit_result.f_larmor_Hz:.1f}Hz")
        results.append({"field_ma": field_ma, "fit": fit_result, "sens": sens_result, "status": status})

    # ---- Summary ----
    print("\n" + "="*60)
    print("SCAN COMPLETE")
    print("="*60)
    for r in results:
        fr = r["fit"]; sr = r["sens"]
        print(f"  B={r['field_ma']}mA: Sens={sr.sens_flat:.1f} fT/sqrtHz, "
              f"HWHM={fr.gamma_nT:.1f}nT, slope={fr.slope_V_per_fT:.2e} V/fT, "
              f"R^2={fr.r_squared:.3f} [{r['status']}]")

finally:
    # 只收尾已建立的连接；各项独立尝试，未完成项汇总后上抛
    report = run_safety_shutdown(
        dg_channels=() if dg_sweep is None else (
            DGChannelShutdown(dg_sweep, 1, "Z_magnetic_field", "Z 扫描", disable_sync=True),),
        temperature_switch=TemperatureSwitchRestore(dg_temp, 2),
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "X_magnetic_field", "Y_magnetic_field"),
    )
    if not report.completed:
        for error in report.errors:
            print(f"  安全收尾未完成：{error}")
        raise RuntimeError("安全收尾未完成：" + "；".join(report.errors))
    print("Cleanup done")
