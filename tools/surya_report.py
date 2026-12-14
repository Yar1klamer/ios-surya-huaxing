#!/usr/bin/env python3
"""Summarize one SURYA USB capture. Never echo log text, addresses or device IDs."""
import argparse
import json
from pathlib import Path
import re
import surya_log


RESTART_ERRORS = {
    b'reset returned without restarting': 'PSCI',
    b'PS_HOLD returned without restarting': 'PS_HOLD',
    b'PON verification failed, reset withheld': 'PON',
    b'IMEM readback failed': 'IMEM',
    b'reset refused, no verified PON reason': 'PON',
    b'final UFS sync failed, reset withheld': 'UFS',
    b'host disconnected, cancelled': 'USB',
    b'bootloader return unavailable': 'prepare',
    b'shutdown returned ': 'shutdown',
}


def cpu_progress(data):
    """Track attempted startup, PSCI acceptance and actual SGI response separately."""
    result = {}
    for m in re.finditer(rb'(?m)^SWEET CPU: cpu=([0-7]) (CPU_ON target=\S+ |'
                         rb'PSCI CPU_ON rc=(-?\d{1,10})\r?$|NOT registered \(|'
                         rb'mpidr=0x[0-9A-Fa-f]+ (?:came alive; SGI1 OK|NOT alive after 5s)\r?$)', data):
        cpu = m[1].decode()
        if m[2].startswith(b'CPU_ON'):
            result[cpu] = {'stage': 'requested'}
            continue
        item = result.setdefault(cpu, {})
        if m[3] is not None:
            item['rc'] = int(m[3])
            if item['rc']:
                item['stage'] = 'rejected'
            elif item.get('stage') != 'sgi1':
                item['stage'] = 'accepted'
        elif b'NOT registered' in m[2]:
            item['stage'] = 'unregistered'
        elif b'NOT alive' in m[2]:
            item['stage'] = 'timeout'
        elif not item.get('rc'):
            item['stage'] = 'sgi1'
    return result


def summarize(data):
    """Keep whitelisted measurements only. A capture may begin mid-boot."""
    # CPU initialization precedes the USB banner. A DTR replay may repeat
    # the whole sequence. Never combine earlier boot evidence with this one.
    starts = list(re.finditer(rb'(?m)^SWEET CPU: requested=[1-8] selected=', data))
    if starts:
        data = data[starts[-1].start():]
    banners = list(re.finditer(rb'(?m)^SURYA GUI: USB console enabled, disk logging off\r?$', data))
    if len(banners) > 1:
        data = data[banners[-1].start():]
    beats = list(surya_log.BEAT.finditer(data))
    cpus = re.search(rb'(?m)^SWEET CPU: ([1-8])/([1-8]) CPUs initialized, SGI1 verified\r?$', data)
    frames = re.findall(rb'(?m)^SURYA FB: copies=(\d{1,20}) missed_vsync=(\d{1,20}) empty=(\d{1,20})\r?$', data)
    screen = re.findall(rb'(?m)^SWEET FB: display (on|off)\r?$', data)
    queues = re.findall(rb'(?m)^SURYA RADIO WLAN: indices_valid=([01]) tx_used=(\d{1,7}) rx_used=(\d{1,7})\r?$', data)
    lab = surya_log.LAB_READY.search(data)
    fault = next((name for marker, name in RESTART_ERRORS.items()
                  if b'SURYA LAB: ' + marker in data), None)
    probe = re.search(rb'(?m)^SURYA OSM: online=([1-8]) mode=[12] bench=1\r?$', data)
    freq = re.findall(rb'(?m)^SURYA OSM (A55|A76)\[[0-7]\]: requested row \d{1,10} -> \d{1,10} \((\d{1,8}) kHz\)', data)
    deltas = re.findall(rb'(?m)^SURYA OSM (A55|A76): counter delta in ~1 ms = (\d{1,10})', data)
    smem = re.search(rb'(?m)^SURYA RADIO WLAN: SMEM code=(\d{1,2}) GLINK descriptor=(\d{1,7}) tx=(\d{1,7}) rx=(\d{1,7})', data)
    uart = re.search(rb'(?m)^SURYA RADIO BT: GENI SE3 protocol=(\d{1,3}) fw=\S+ uart=([01])', data)
    gpu = re.search(rb'(?m)^SURYA CORE: completion=(\d{1,3}) stop=(-?\d{1,10}) '
                    rb'faults=((?:0x[a-fA-F0-9]{1,8}|0)(?:/(?:0x[a-fA-F0-9]{1,8}|0)){3})\r?$', data)
    batch = re.search(rb'(?m)^SURYA CORE: batch matches=([0-8])/8\r?$', data)
    sqe = re.search(rb'(?m)^SURYA CORE: SQE startup irq=(0x[a-fA-F0-9]{1,8}|0) ', data)
    return {
        'gui_usb_banner': bool(banners),
        'cpu_sgi1': [int(cpus[1]), int(cpus[2])] if cpus else None,
        'cpu_progress': cpu_progress(data),
        'lab_seconds': int(lab[1]) if lab else None,
        'ram_cpus': int(probe[1]) if probe else None,
        'ram_complete': b'SURYA BENCH: RAM test complete' in data,
        'restart_error': fault,
        'pshold_mapped': b'SURYA LAB: PS_HOLD mapped' in data,
        'shutdown_requested': b'SURYA LAB: shutdown requested, syncing iOS' in data,
        'return_unavailable': b'SURYA LAB: bootloader return unavailable' in data,
        'cpu_votes_khz': {cluster.decode(): [int(f) for c, f in freq if c == cluster]
                          for cluster in (b'A55', b'A76') if any(c == cluster for c, f in freq)},
        'counter_delta': {c.decode(): int(d) for c, d in deltas},
        'touch_driver_ready': b'SURYA TOUCH: firmware ready, 1080x2400' in data,
        'springboard_seen': bool(re.search(rb'(?m)^(\|SpringBoard\||SWEET SURF: SpringBoard )', data)),
        'heartbeat': int(beats[-1][1]) if beats else None,
        'first_present': beats[-1][2] == b'1' if beats else None,
        'last_display_request': screen[-1].decode('ascii') if screen else None,
        'frame_counters': dict(zip(('copies', 'missed_vsync', 'empty'), map(int, frames[-1]))) if frames else None,
        'gpu_result': {'completion': int(gpu[1]), 'stop': int(gpu[2]),
                       'faults': any(int(x, 16) for x in gpu[3].split(b'/'))} if gpu else None,
        'gpu_scratch': b'SURYA CORE: scratch readback=0x6180cafe expected=0x6180cafe' in data,
        'gpu_sqe_irq': int(sqe[1], 16) if sqe else None,
        'gpu_batch_matches': int(batch[1]) if batch else None,
        'gpu_returned': b'SURYA BENCH: GPU diagnostic returned' in data,
        'accelerator_queries': len(re.findall(rb'(?m)^IOK backboardd: matching [^\n]{0,400}>IOAcceleratorES<', data)),
        'bluetooth_no_device': data.count(b'|bluetoothd| No bluetooth on this device.'),
        'bluetooth_address_missing': b'|bluetoothd| bluetooth: Not a valid MAC address (all 00s).' in data,
        'wifid_lines': len(re.findall(rb'(?m)^\|wifid\|', data)),
        'glink': dict(zip(('valid', 'tx_used', 'rx_used'), map(int, queues[-1]))) if queues else None,
        'smem': dict(zip(('code', 'descriptor', 'tx', 'rx'), map(int, smem.groups()))) if smem else None,
        'bluetooth_uart': uart[2] == b'1' if uart else None,
        'uart_clocks_unavailable': (b'SURYA RADIO BT: SE3 clocks not all voted' in data or
                                    b'SURYA RADIO BT: gated branch=' in data),
        'rtc_seeded': b'SURYA RTC: initialized XNU calendar from read-only PM6150' in data,
        'epoch_date_seen': bool(re.search(rb'(?m)^\|SpringBoard\| (?:1969-12-31|1970-01-01) ', data)),
        'panic_marker': bool(re.search(rb'(?m)^(?:panic\(cpu |SWEET EARLY PANIC:)', data)),
    }


def read_capture(folder):
    status = surya_log.read_status(folder)
    name = status.get('file')
    if not isinstance(name, str) or not surya_log.LOG_NAME.fullmatch(name):
        raise ValueError('No capture for this connection yet')
    path = folder / name
    if path.is_symlink() or not path.is_file():
        raise ValueError('Current capture is unavailable')
    return path.read_bytes()


def render(r):
    def flag(value):
        return {True: 'да', False: 'нет', None: 'нет данных'}[value]

    cpu = '/'.join(map(str, r['cpu_sgi1'])) if r['cpu_sgi1'] else 'нет данных'
    lines = [
        'POCO X3 NFC  /  последний файл журнала USB',
        'Сигнал ядра № ' + str(r['heartbeat'] or '—'),
        'Связь между ядрами CPU подтверждена  ' + cpu,
        'Драйвер сенсора готов  ' + flag(r['touch_driver_ready']),
        'Есть сообщения SpringBoard  ' + flag(r['springboard_seen']),
        'Первый кадр по данным ядра  ' + flag(r['first_present']),
        'Запросы backboardd к IOAcceleratorES  ' + str(r['accelerator_queries']),
        'Сообщения bluetoothd об отсутствии устройства  ' + str(r['bluetooth_no_device']),
        'Нулевой адрес Bluetooth обнаружен  ' + flag(r['bluetooth_address_missing']),
        'Строки от wifid  ' + str(r['wifid_lines']),
        'Дата 1969 или 1970 года в SpringBoard  ' + flag(r['epoch_date_seen']),
        'Обнаружена строка паники ядра  ' + flag(r['panic_marker']),
    ]
    stages = {'requested': 'запрос запуска', 'accepted': 'PSCI принял запрос',
              'rejected': 'отказ PSCI', 'sgi1': 'получен SGI1',
              'unregistered': 'нет регистрации в IOKit', 'timeout': 'истекло время запуска'}
    for cpu, item in sorted(r.get('cpu_progress', {}).items()):
        rc = f", PSCI rc={item['rc']}" if 'rc' in item else ''
        lines.append('CPU ' + cpu + '  ' + stages[item['stage']] + rc)
    if r['frame_counters']:
        lines += ['Показано кадров  ' + str(r['frame_counters']['copies']),
                  'Пропущено тактов  ' + str(r['frame_counters']['missed_vsync'])]
    if r['glink']:
        lines.append('Корректные индексы GLINK  ' + flag(bool(r['glink']['valid'])))
    if r['smem']:
        lines.append('Проверка SMEM для Wi-Fi вернула код ' + str(r['smem']['code']))
        lines.append('Размеры очередей GLINK в байтах  TX {tx}, RX {rx}'.format(**r['smem']))
    if r['uart_clocks_unavailable']:
        lines.append('Нет подтверждения тактирования UART Bluetooth')
    if r['bluetooth_uart'] is not None:
        lines.append('GENI SE3 в режиме UART для Bluetooth  ' + flag(r['bluetooth_uart']))
    if r['gpu_sqe_irq'] is not None:
        lines.append('Состояние прерываний перед первой командой Adreno  ' + hex(r['gpu_sqe_irq']))
    if r['gpu_batch_matches'] is not None:
        lines.append('Проверено записей Adreno  ' + str(r['gpu_batch_matches']) + ' из 8')
    if r['gpu_result'] or r['gpu_returned'] or r['gpu_scratch']:
        lines.append('GPU вернул тестовое значение  ' + flag(r['gpu_scratch']))
        lines.append('Поток тестирования GPU завершился  ' + flag(r['gpu_returned']))
        if r['gpu_result']:
            lines.append('Результат GPU  {completion}, остановка {stop}'.format(**r['gpu_result']))
            lines.append('Есть ошибки в регистрах GPU  ' + flag(r['gpu_result']['faults']))
            stops = {14: 'Проблема запуска SQE до первой команды',
                     15: 'Серия команд GPU не завершилась',
                     16: 'Содержимое тестовой страницы не совпало'}
            if r['gpu_result']['stop'] in stops:
                lines.append(stops[r['gpu_result']['stop']])
    if r['cpu_votes_khz']:
        for key, values in r['cpu_votes_khz'].items():
            lines.append('Запросы частот ' + key + ' в кГц  ' + ', '.join(map(str, values)))
    if r['lab_seconds'] is not None:
        lines.append('Возврат в Fastboot  ' + ('по запросу ПК' if not r['lab_seconds'] else 'таймер 180 с'))
    if r['return_unavailable']:
        lines.append('Ядро не смогло подготовить возврат в Fastboot')
    if r['shutdown_requested']:
        lines.append('Запрошено завершение iOS')
    if r['ram_cpus'] is not None:
        lines += ['Ядер в тесте из оперативной памяти  ' + str(r['ram_cpus']),
                  'Тест дошёл до таймера возврата  ' + flag(r['ram_complete'])]
    if r['restart_error']:
        lines.append('Возврат в Fastboot не выполнен, этап ' + r['restart_error'])
    return '\n'.join(lines + ['', 'Проверяются только строки в этом файле. Возможен повтор буфера.',
                              'Показ кадра не подтверждает работу GPU. Отсутствие строк от службы',
                              'не доказывает её остановку. Текущее состояние записи смотри в Status.cmd.'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', nargs='?', type=Path)
    parser.add_argument('--dir', type=Path, default=Path(__file__).resolve().parent / 'surya-logs')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        data = args.capture.read_bytes() if args.capture else read_capture(args.dir)
    except (OSError, ValueError):
        parser.error('No readable USB capture yet. Check the recorder status.')
    report = summarize(data)
    print(json.dumps(report, indent=2) if args.json else render(report))


if __name__ == '__main__':
    main()
