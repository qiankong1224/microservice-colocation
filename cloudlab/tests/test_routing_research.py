from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'research'))
try:
    import sqlglot
except ImportError:
    sqlglot=None


@unittest.skipIf(sqlglot is None,'dedicated routing environment requires SQLGlot30.41.0')
class RoutingResearchTests(unittest.TestCase):
    def setUp(self):
        import routing_features as features
        import routing_policies as policies
        self.f=features;self.p=policies
        self.schema='CREATE TABLE customers(id INT PRIMARY KEY,name TEXT); CREATE TABLE orders(id INT,customer_id INT,amount INT,FOREIGN KEY(customer_id) REFERENCES customers(id));'
        self.features=features.online_features(question='Count orders above 50 during 2026 for each customer',schema=self.schema,agent_role='SQL',branch_count=1)

    def test_online_contract_rejects_gold_and_labels(self):
        self.assertEqual(self.features['table_count'],2);self.assertEqual(self.features['column_count'],5)
        self.assertEqual(self.features['foreign_key_count'],1)
        for key in ('SQL','answer','difficulty','gt_join_count'):
            with self.assertRaises(ValueError):self.f.validate_online({**self.features,key:'leak'})
        with self.assertRaises(TypeError):self.f.online_features(question='x',schema=self.schema,agent_role='SQL',branch_count=1,SQL='SELECT 1')

    def test_ast_ignores_keywords_in_literals_and_counts_nested_select(self):
        result=self.f.offline_gold_features("SELECT SUM(amount), 'JOIN SELECT OVER' FROM orders o JOIN customers c ON o.customer_id=c.id WHERE amount>(SELECT AVG(amount) FROM orders)")
        self.assertEqual(result['gt_join_count'],1);self.assertEqual(result['gt_select_ancestor_depth'],1)
        self.assertEqual(result['gt_aggregate_count'],2);self.assertEqual(result['gt_window_count'],0)
        with self.assertRaises(ValueError):self.f.offline_gold_features('DELETE FROM orders')

    def test_all_policies_select_only_declared_profiles_without_model_calls(self):
        profiles=self.p.synthetic_profiles()
        for policy in self.p.POLICIES:
            result=self.p.route(policy,self.features,profiles)
            self.assertIn(result['selected_model'],[p.model_id for p in profiles]);self.assertEqual(result['actual_model_calls'],0)
            self.assertFalse(result['semantic_quality_verified']);self.assertEqual(result['profile_sources'],['synthetic'])
        self.assertEqual(self.p.route('fixed-cheap',self.features,profiles)['selected_model'],'mock-cheap')
        self.assertEqual(self.p.route('fixed-strong',self.features,profiles)['selected_model'],'mock-strong')
        hard={**self.features,'question_words':500,'condition_markers':10,'branch_count':6}
        self.assertEqual(self.p.route('workflow-aware',hard,profiles)['selected_model'],'mock-strong')
        self.assertEqual(self.p.route('verification-aware',hard,profiles)['verification_model'],'mock-strong')

    def test_execution_success_does_not_imply_semantic_success(self):
        row={'task_id':'t','database_id':'d','role':'SQL','model_id':'mock-cheap','prompt_version':'v1',
             'execution_correct':True,'semantic_correct':False,'input_tokens':None,'output_tokens':None,
             'latency_ms':None,'cost':None,'error_type':None,'observation_source':'synthetic'}
        result=self.p.validate_observation(row);self.assertFalse(result['semantic_correct'])


if __name__=='__main__':unittest.main()
