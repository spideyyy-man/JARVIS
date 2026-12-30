assert 'MODEL' in globals() and 'WARM_DEV' in globals(), 'Training kernel unavailable'
assert str(WARM_SHA)=='8490a8da83c0d016f555d750f7da28d52c0088062ec40f25f9e225224b0c7354', 'Cloud warm-up hash differs from verified local backup'
assert sha_file(WARM_ZIP)==WARM_SHA, 'Cloud checkpoint integrity failure'
assert not HISTORY, 'Pilot already started; inspect before retry'
def download_stage(z):
    print('CLI_BACKUP_REQUIRED',str(z),'SHA256',sha_file(z),flush=True)
# 9 — Limited RL pilot after a verified warmup backup
WARM_BACKUP_VERIFIED=True
assert WARM_BACKUP_VERIFIED,'Verify downloaded warm-up ZIP first.'
assert len(WARM_HISTORY)==WARM_STEPS and sum(x['updated'] for x in WARM_HISTORY)>=.8*WARM_STEPS,'Warmup optimizer failures.'
wm=WARM_DEV['metrics']; sm=START_DEV['metrics']
assert wm['success']>=.25 and wm['valid_episode_fraction']>=.60,'Warmup quality insufficient. Save results; do not run RL.'
assert wm['success']>=sm['success']-.05 and wm['unsafe']==0,'Warmup regressed or attempted a prohibited action.'
assert not HISTORY,'RL already started; do not rerun.'
OPT,SCALER=new_optimizer(RL_LR)
run_rl(PILOT_GROUPS,PILOT_TARGET);PILOT_DEV=evaluate(MODEL,TOK,DEV,DEVICE,EVAL_BATCH);write_json('pilot_dev.json',PILOT_DEV)
print('PILOT',PILOT_DEV['metrics']);PILOT_ZIP,PILOT_SHA=save_stage('pilot');download_stage(PILOT_ZIP)

print('PILOT_COMPLETE: stop for backup and gate',flush=True)
