"""默认播放角色、单进程判定与断线重读的离线回归。"""
import sys
from pathlib import Path
import unittest
from PySide6.QtCore import QCoreApplication
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from default_output import PlaybackLease,ROLES
from app_audio import sole_player
from device import Headset,State


class DefaultOutputTests(unittest.TestCase):
    def setUp(self):
        self.role={"0/0":"eh","0/1":"eh","0/2":"voice","1/0":"mic","1/1":"input","1/2":"chat"}
        self.before=self.role.copy()
        self.lease=PlaybackLease("eh","vb")

    def take(self):
        self.lease.update(self.role.copy,self.role.__setitem__)

    def release(self):
        self.lease.restore(self.role.copy,self.role.__setitem__)

    def test_lease_only_music_when_headphones_are_default(self):
        self.take()
        self.assertEqual(self.role,{**self.before,**dict.fromkeys(ROLES,"vb")})
        self.release()
        self.assertEqual(self.role,self.before)
        for key in ROLES:
            for value in ("speaker","vb",None):
                self.role={**self.before,key:value}
                self.take()
                self.release()
                self.assertEqual(self.role,{**self.before,key:value})

    def test_manual_switch_has_priority_until_reenabled(self):
        self.take()
        self.role["0/0"]="speaker"
        self.take()
        self.assertTrue(self.lease.manual)
        self.assertEqual(self.role,{**self.before,"0/0":"speaker"})
        self.role=self.before.copy()
        self.take()
        self.assertEqual(self.role,self.before)

    def test_second_write_failure_rolls_back_first(self):
        def change(key,target):
            if key=="0/1" and target=="vb":raise OSError("unavailable")
            self.role[key]=target
        with self.assertRaises(OSError):self.lease.update(self.role.copy,change)
        self.assertEqual(self.role,self.before)
        self.assertFalse(self.lease.owned)

    def test_roles_grouped_by_windows(self):
        def together(key,target):
            self.role.update(dict.fromkeys(ROLES,target))
        self.lease.update(self.role.copy,together)
        self.assertEqual(self.lease.owned,set(ROLES))
        self.lease.restore(self.role.copy,together)
        self.assertEqual(self.role,self.before)

    def test_only_one_other_known_application_can_accelerate(self):
        for active in (set(),{5},{5,0},{5,4},{5,30,92},{5,30,0}):
            self.assertIsNone(sole_player(active,5))
        self.assertEqual(sole_player({30,5},5),30)

    def test_recover_reads_only_and_manual_release_cancels(self):
        app=QCoreApplication.instance() or QCoreApplication([])
        h=Headset()
        h.enabled=True
        h.state=State(40,2,0,3,0,0,1)
        h.queue=[("eq 1",1)]
        h.disconnect_device("offline")
        self.assertTrue(h.recovery.isActive())
        self.assertFalse(h.queue)
        h.close()
        self.assertFalse(h.recovery.isActive())
        self.assertIsNone(h.state)
