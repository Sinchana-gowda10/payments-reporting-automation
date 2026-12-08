# Scheduling the reports with Windows Task Scheduler

The pack is one command, so it can be scheduled like any other program. `run_weekly.bat` runs the weekly report "as of" yesterday. A Monday 7:00 run therefore covers the week to Sunday.

## 1. Test the batch file by hand

```powershell
cd C:\Projects\automated-sales-reporting
.\run_weekly.bat
echo $LASTEXITCODE        # 0 = success, 2 = stopped by validation, 1 = error
```

## 2. Create the task (GUI)

1. Open **Task Scheduler** (Start, type "Task Scheduler").
2. Choose **Action → Create Task…** (not "Basic Task", so you get all the options).
3. **General** tab:
   - Name: `Payments weekly report`.
   - Select **Run whether user is logged on or not** if the PC may be locked.
4. **Triggers** tab: **New…**, then **Weekly**, **Monday**, **07:00**.
5. **Actions** tab: **New…**, then **Start a program**:
   - Program/script: `C:\Projects\automated-sales-reporting\run_weekly.bat`
   - Start in: `C:\Projects\automated-sales-reporting`
6. **Settings** tab:
   - Tick **Run task as soon as possible after a scheduled start is missed**.
   - Set **Stop the task if it runs longer than** to 30 minutes.
7. Click **OK** and enter your Windows password if asked.

## 3. Or create it from the command line

```powershell
schtasks /Create /TN "Payments weekly report" /SC WEEKLY /D MON /ST 07:00 `
  /TR "C:\Projects\automated-sales-reporting\run_weekly.bat"
schtasks /Run /TN "Payments weekly report"      # run once now to test
schtasks /Query /TN "Payments weekly report" /V /FO LIST
```

## Monthly and quarterly runs

Copy `run_weekly.bat` to `run_monthly.bat` and change `--period weekly` to `--period monthly`. Then schedule it **Monthly** on day 1 at 07:00. Because the as-of date is yesterday, the run covers the full previous month.

Quarterly works the same way. Schedule it **Monthly** on day 1 and select only **January, April, July and October**.

## Checking that it ran

- **Task Scheduler**: the *Last Run Result* column shows `0x0` for success and `0x2` when the validation gate stopped the run.
- **`output/run_history.csv`** has one row per run with status, check counts, runtime and git commit.
- **`output/run.log`** holds the full log. When a run is stopped, the log names the failed checks. They are also listed in `output/<run>/validation_report.xlsx`.
- If the commentary should use Claude, `.env` must contain `ANTHROPIC_API_KEY`. The task reads it from the project folder. Without a key the run still succeeds with rule-based commentary.
