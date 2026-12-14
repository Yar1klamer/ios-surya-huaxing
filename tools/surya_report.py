#!/usr/bin/env python3
"""Summarize one SURYA USB capture. Never echo log text, addresses or device IDs."""
import argparse
import json
from pathlib import Path
import re
import surya_log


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
    return {
        'gui_usb_banner': bool(banners),
        'cpu_sgi1': [int(cpus[1]), int(cpus[2])] if cpus else None,
        'touch_driver_ready': b'SURYA TOUCH: firmware ready, 1080x2400' in data,
        'springboard_seen': bool(re.search(rb'(?m)^(\|SpringBoard\||SWEET SURF: SpringBoard )', data)),
        'heartbeat': int(beats[-1][1]) if beats else None,
        'first_present': beats[-1][2] == b'1' if beats else None,
        'last_display_request': screen[-1].decode('ascii') if screen else None,
        'frame_counters': dict(zip(('copies', 'missed_vsync', 'empty'), map(int, frames[-1]))) if frames else None,
        'accelerator_queries': len(re.findall(rb'(?m)^IOK backboardd: matching [^\n]{0,400}>IOAcceleratorES<', data)),
        'bluetooth_no_device': data.count(b'|bluetoothd| No bluetooth on this device.'),
        'bluetooth_address_missing': b'|bluetoothd| bluetooth: Not a valid MAC address (all 00s).' in data,
        'wifid_lines': len(re.findall(rb'(?m)^\|wifid\|', data)),
        'glink': dict(zip(('valid', 'tx_used', 'rx_used'), map(int, queues[-1]))) if queues else None,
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
    if r['frame_counters']:
        lines += ['Показано кадров  ' + str(r['frame_counters']['copies']),
                  'Пропущено тактов  ' + str(r['frame_counters']['missed_vsync'])]
    if r['glink']:
        lines.append('Корректные индексы GLINK  ' + flag(bool(r['glink']['valid'])))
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
