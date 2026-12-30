import torch, shutil
from pathlib import Path
assert torch.cuda.is_available(), 'CUDA not available'
free,total=torch.cuda.mem_get_info()
print('GPU:',torch.cuda.get_device_name(0),'FREE_GIB:',round(free/2**30,2),'TOTAL_GIB:',round(total/2**30,2),'BF16:',torch.cuda.is_bf16_supported())
print('DISK_FREE_GIB:',round(shutil.disk_usage('/content').free/2**30,2))
assert free>=28*2**30 and torch.cuda.is_bf16_supported(), 'GPU below configured requirements'
assert shutil.disk_usage('/content').free>=45*2**30,'Insufficient free disk'
print('PREFLIGHT_OK')
