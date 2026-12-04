
use
```
python -m venv --system-site-packages venv
source venv/bin/activate

pip install -r Clipping/requirements.txt
pip install open-image-models --no-deps
pip uninstall opencv-python opencv-python-headless opencv-contrib-python
pip uninstall onnxruntime onnxruntime-gpu -y
pip install onnxruntime-gpu --force-reinstall
```
if you want python to be able to use CUDA
