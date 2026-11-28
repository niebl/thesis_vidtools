from pathlib import Path
import re
from datetime import datetime, date
from zoneinfo import ZoneInfo
if __package__:
    from .Serializable import Serializable, SerializableCollection
else:
    from Serializable import Serializable, SerializableCollection

class Bookmark(Serializable):
    def __init__(self, pos, path, name, ver=2, oid=None):
        super().__init__(oid=oid)
        self.path = path
        self.pos = pos
        self.name = name
        self.ver = ver

    def to_dict(self):
        data = self._to_dict(exclude_keys=[
            "workdir",
            "parent",
            "verbose",
            "peers"
        ])
        return data
    
    def get_date(self):
        filename = Path(self.path).stem
        title_stamp = re.search(r"\d+", filename).group()
        if len(title_stamp) != 14:
            #something went wrong
            raise Exception(f"filename contains wrong timestamp: {filename}")
            return None
        time = datetime.strptime(title_stamp, '%Y%m%d%H%M%S').replace(tzinfo=ZoneInfo("Europe/Berlin"))
        return date.fromtimestamp(time.timestamp())

    def update_filename(self):
        #name = filename @ HH:MM:SS.ms
        hours = int(self.pos / 3600)
        minutes = int((self.pos % 3600) / 60)
        seconds = int(self.pos % 60)
        ms = int((self.pos % 1) * 1000)
        filename = Path(self.path).name
        self.name = f"{filename} @ {hours:02d}:{minutes:02d}:{seconds:02d}.{ms:03d}"
        return self