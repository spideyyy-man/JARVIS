# JARVIS V4 — Reasoning Lab
CPU validation passed. GPU training and public dataset fetching have not been tested.
V3 is preserved, and no runtime is allocated automatically.
Use a single named runtime and check compute-unit balance first.

## 1. In Ubuntu (WSL)
cd "/mnt/d/spideyy/Automation and Agents/Jarvis/training"
python3 V4_Reasoning_Lab.py selftest
colab usage
# Only when ready to use GPU compute units:
colab new -s jarvis-v4 --gpu T4
colab status -s jarvis-v4

## 2. Upload verified source and script
python3 colab_transfer.py upload --session jarvis-v4 --local /mnt/c/Users/GOD/Downloads/jarvis_lab_v3_warmup.zip --remote /content/jarvis_lab_v3_warmup.zip --sha256 8490a8da83c0d016f555d750f7da28d52c0088062ec40f25f9e225224b0c7354
colab upload -s jarvis-v4 V4_Reasoning_Lab.py /content/V4_Reasoning_Lab.py

## 3. Install known V3 versions + datasets, then prepare
printf '%s\n' "import subprocess,sys; subprocess.run([sys.executable,'-m','pip','install','-q','transformers==4.55.4','peft==0.17.1','accelerate==1.10.1','datasets==3.6.0'],check=True)" | colab exec -s jarvis-v4 --timeout 900
printf '%s\n' "import runpy,sys; sys.argv=['/content/V4_Reasoning_Lab.py','prepare','--resolve-public']; runpy.run_path(sys.argv[0],run_name='__main__')" | colab exec -s jarvis-v4 --timeout 900

## 4. Warmup only
printf '%s\n' "import runpy,sys; sys.argv=['/content/V4_Reasoning_Lab.py','warmup']; runpy.run_path(sys.argv[0],run_name='__main__')" | colab exec -s jarvis-v4 --timeout 1800
# Record BACKUP_REQUIRED path and SHA256 from output. Download using transfer helper:
# python3 colab_transfer.py download --session jarvis-v4 --remote /content/jarvis_v4/jarvis_v4_warmup.zip --local /mnt/c/Users/GOD/Downloads/jarvis_v4_warmup.zip --sha256 <printed_sha>
# Use actual verified SHA, not the placeholder. Inspect report.json within archive.
# If the development gate fails, do not continue RL. Preserve backup.

## 5. Pilot and optional extended RL
# After verifying the local backup, run the same runpy command with:
# ['...','pilot','--backup-sha','<verified warmup hash>']
# Back up jarvis_v4_pilot.zip using printed hash.
# Extend only if pilot report gate_pass is true:
# ['...','extend','--backup-sha','<verified pilot hash>']
# Back up jarvis_v4_extend.zip. Separate optimizers at each stage; not exact mid-stage resume.
# Never rerun a stage after its started marker exists. Inspect/recover instead.

## 6. Frozen evaluation (once)
# Select checkpoint using development reports only. No more training after evaluation.
# ['...','evaluate','--stage','warmup|pilot|extend','--backup-sha','<verified chosen archive hash>']
# Download jarvis_v4_evaluation.zip with its printed SHA.
# Release runtime after all checkpoints and evaluation archive are verified:
# colab stop -s jarvis-v4
# colab sessions

## Benchmarks and scope
- Public test-only samples: GSM8K main, ARC-Challenge, MMLU restricted to seven math/logic/economics subjects.
- 128 deterministic test items per dataset, pinned revisions resolved in prepare.
- Same samples/prompts/scoring for V3 and V4. Not official full-dataset leaderboard scores.
- New synthetic bank: six reasoning families with held-out prompt/structure variants, 36 counterfactual pairs.
- V3 rehearsal uses original training split only. V3 dev guards retention. Old V3 test and new tests are not used for gradient updates.
- 96 SFT steps. Pilot capped at 16 groups/8 updates; stop early at 12 groups if zero updates.
- Extension capped at 150 total groups/50 total updates; 90-minute RL phase ceiling (checked between groups).
- Gates require safe V3 retention, development performance and informative updates. V4 research targets do not guarantee improvement.
- All simulation only; no real app execution, permissions changes, or access to personal data.
- Sources: https://arxiv.org/abs/2503.14476 ; https://huggingface.co/datasets/openai/gsm8k ; https://huggingface.co/datasets/allenai/ai2_arc ; https://huggingface.co/datasets/cais/mmlu .
