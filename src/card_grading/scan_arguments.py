"""One operator choice per setting for a scan or file import."""

import argparse


class ScanSetting(argparse.Action):
    """Reject an empty choice or a later flag silently overriding the confirmed load."""

    def __call__(self, parser, namespace, values, option_string=None):
        specified = vars(namespace).setdefault("_scan_settings", set())
        if self.dest in specified:
            raise argparse.ArgumentError(self, "choose this setting only once per load")
        items = values if isinstance(values, list) else [values]
        if any(isinstance(item, str) and not item.strip() for item in items):
            raise argparse.ArgumentError(self, "provide a nonempty value")
        specified.add(self.dest)
        setattr(namespace, self.dest, values)
