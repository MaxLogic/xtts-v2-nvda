# coding: utf-8

import addonHandler
import globalPluginHandler
import gui
from logHandler import log
import wx

from . import service
from .voice_manager import MaxLogicVoiceManagerDialog
from ._ui import show_modal


addonHandler.initTranslation()


_dialog = None


def open_manager():
	"""Open the voice manager, or bring the open one to the front."""
	global _dialog
	# A destroyed wx window is falsy.
	if _dialog:
		_dialog.Raise()
		return
	_dialog = MaxLogicVoiceManagerDialog()
	show_modal(_dialog)


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self, *args, **kwargs):
		super(GlobalPlugin, self).__init__(*args, **kwargs)
		self._menu_item = gui.mainFrame.sysTrayIcon.menu.Insert(
			4,
			wx.ID_ANY,
			_("MaxLogic XTTS v2 &voice manager..."),
			_("Open the voice manager to install, remove, preview, or manage MaxLogic XTTS v2 voice profiles"),
		)
		gui.mainFrame.sysTrayIcon.menu.Bind(wx.EVT_MENU, self.on_open_manager, self._menu_item)

	def on_open_manager(self, event):
		open_manager()

	def terminate(self):
		# Each step on its own, so that one failure does not leave the helper process or the menu item behind.
		for step in (
			service.stop_preview,
			# NVDA is waiting, so a running sample or cloning job gets two seconds before its helper is killed.
			lambda: service.close_preview_helper(timeout=2),
			service.close_preview_player,
			lambda: gui.mainFrame.sysTrayIcon.menu.DestroyItem(self._menu_item),
		):
			try:
				step()
			except Exception:
				log.warning("MaxLogic XTTS v2 manager cleanup failed", exc_info=True)
