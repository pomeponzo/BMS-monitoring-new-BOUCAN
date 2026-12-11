import unittest
from protocol import *

class ProtocolTests(unittest.TestCase):
    def test_read(self):
        self.assertEqual(STATUS.hex(),"d2030000003ed7b9")
    def test_mos(self):
        self.assertEqual(mos_request("charge",False).hex(),"d20600a500008a4a")
    def test_status(self):
        d=bytearray(124)
        for o,v in [(0,3362),(2,3363),(4,3363),(6,3363),(64,66),(66,66),(80,134),(82,30046),(84,857),(96,2399),(98,4),(100,2),(102,2),(106,1),(108,1)]:
            d[o:o+2]=v.to_bytes(2,"big")
        d[117]=1
        s=status(d)
        self.assertEqual(s["soc"],85.7)
        self.assertEqual(s["current"],4.6)
        self.assertEqual(s["alarms"],["Cell overvoltage L1"])
        self.assertEqual(s["cells"],[3362,3363,3363,3363])
    def test_parser(self):
        p=frame(bytes([0xd2,3,124])+bytes(124))
        a=Parser()
        self.assertEqual(a.feed(p[:19]),[])
        self.assertEqual(a.feed(p[19:]+p),[p,p])
    def test_journal(self):
        d=bytearray(133)
        for o,v in [(0,1),(2,12),(13,134),(15,30046),(17,857),(31,3362)]:
            d[o:o+2]=v.to_bytes(2,"big")
        d[5:11]=bytes([26,11,25,15,10,0])
        e=journal(d)
        self.assertEqual(e["date"],"2026-11-25T15:10:00")
        self.assertEqual(e["soc"],85.7)
        self.assertIsNone(journal(bytes(133)))

if __name__=="__main__": unittest.main()
