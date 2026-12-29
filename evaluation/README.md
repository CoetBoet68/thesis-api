# Operation selection and ablation

## Repeat the calculations

Use Git and Python 3.12 with pip and venv. Run these commands in a terminal on macOS or Linux. If you have already checked out `thesis-v1`, start at the third command in the repository root.

```sh
git clone -b thesis-v1 https://github.com/CoetBoet68/thesis-api.git
cd thesis-api
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r evaluation/requirements-test.txt
python -B evaluation/reproduce.py
```

[The dependency list](requirements-test.txt) applies to these checks only. After installation the check runs locally on the saved observations. No other repository, provider account, model download or running service is required. The script verifies [the checksums](SHA256SUMS) before scoring. A successful run ends with `All checks passed.` This means the calculations agree with the recorded results. Individual methods may still miss a performance target.

## Check the results

[The 120 requests](routing/challenge.jsonl) and [the paired runs](routing/evidence/) provide the comparison in Figure 29. Before revision, 110 requests had the correct operation and arguments with the mapper and 91 without it. The repeated test gave 120 and 94. The same 120 requests informed the revision, so the repeat measures regression performance.

Table 26 uses two separate sets. Compare the predicted and expected operations in [the first run](routing/neural.jsonl), [the revised run](routing/refined.jsonl) and [the final run](routing/meeting.jsonl). The first 40 requests gave 34 then 35 matches. The 36 further requests gave 34 matches on each run. The intervening 120 cases and the development requests are excluded from these totals.
