"""Run in Home Assistant, whose runtime provides the Korean holiday calendar."""

from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import argparse

import holidays


def should_print(day):
    return day.weekday() < 5 and day not in holidays.country_holidays(
        'KR', years=day.year, categories='public', observed=True
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check-date', type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.check_date:
        print('print' if should_print(args.check_date.date()) else 'skip')
        return
    today = datetime.now(ZoneInfo('Asia/Seoul')).date()
    if not should_print(today):
        print('Korean public holiday or weekend')
        return
    token = Path(__file__).with_name('.elementary_tutor_reading_print_token').read_text().strip()
    request = Request('http://192.168.0.4:8765/internal/reading/daily-print', method='POST',
                      headers={'X-Reading-Print-Token': token})
    with urlopen(request, timeout=10) as response:
        print(response.read().decode())


if __name__ == '__main__':
    main()
