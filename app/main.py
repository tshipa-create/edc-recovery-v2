"""
ECS / Lambda entrypoint.

The JOB env var selects which job to run:
  JOB=1  → job1_account_intake  (daily 08:00 SAST)
  JOB=2  → job2_outsource       (daily 09:00 SAST)
  JOB=3  → job3_in_bond         (daily 10:00 SAST)

EventBridge rules pass the JOB value as a container environment override.
"""
import asyncio
import os
import sys


def main():
    job = os.getenv('JOB', '').strip()

    if job == '1':
        from app.jobs.job1_account_intake import run
    elif job == '2':
        from app.jobs.job2_outsource import run
    elif job == '3':
        from app.jobs.job3_in_bond import run
    else:
        print(f"ERROR: JOB env var must be '1', '2', or '3'. Got: '{job}'", file=sys.stderr)
        sys.exit(1)

    asyncio.run(run())


if __name__ == '__main__':
    main()
