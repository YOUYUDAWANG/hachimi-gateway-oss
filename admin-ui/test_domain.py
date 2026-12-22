import unittest
from domain import decorate

class QuotaTests(unittest.TestCase):
    now=1000000000
    def quota(self):
        return {'remaining':60,'observed_at':self.now,'reset_at':self.now+4*3600000,
            'history':[{'at':self.now-(3-i)*1200000,'remaining':90-i*10,'reset_at':self.now+4*3600000} for i in range(4)]}
    def test_estimate(self):
        f=decorate(self.quota(),self.now)['forecast']
        self.assertEqual(f['status'],'estimate');self.assertEqual(f['hours_left'],2)
    def test_stale(self):
        q=self.quota();q['observed_at']=self.now-3600001
        self.assertEqual(decorate(q,self.now)['forecast']['status'],'stale')
    def test_reset_passed(self):
        q=self.quota();q['reset_at']=self.now-1
        self.assertTrue(decorate(q,self.now)['stale'])
    def test_cross_cycle(self):
        q=self.quota();q['history'][0]['reset_at']=1
        self.assertEqual(decorate(q,self.now)['forecast']['status'],'insufficient')
    def test_increase(self):
        q=self.quota();q['history'][2]['remaining']=99
        self.assertEqual(decorate(q,self.now)['forecast']['status'],'insufficient')
    def test_invalid(self):
        for value in [None,float('nan'),-1,101,True]:
            q=self.quota();q['remaining']=value
            self.assertFalse(decorate(q,self.now)['valid'])
    def test_no_rate(self):
        q=self.quota()
        for p in q['history']:p['remaining']=60
        self.assertEqual(decorate(q,self.now)['forecast']['status'],'flat')
    def test_duplicates(self):
        q=self.quota();q['history']=[q['history'][0]]*5
        self.assertEqual(decorate(q,self.now)['forecast']['status'],'insufficient')

if __name__=='__main__':unittest.main()
