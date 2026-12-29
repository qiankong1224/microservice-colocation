"""Pure offline routing interfaces. Demo capabilities are explicitly synthetic.

No network, SDK, credential or model execution code lives in this module.
Execution correctness and semantic correctness remain separate observations.
"""
from dataclasses import dataclass
import math
try:
    from .routing_features import validate_online
except ImportError:
    from routing_features import validate_online

POLICIES=('fixed-cheap','fixed-strong','role-based','difficulty-aware','irt-based','workflow-aware','verification-aware')


@dataclass(frozen=True)
class ModelProfile:
    model_id:str
    ability:float
    estimated_latency_ms:float
    estimated_cost_units:float
    source:str


def synthetic_profiles():
    return [ModelProfile('mock-cheap',.4,300,1,'synthetic'),ModelProfile('mock-strong',2.0,1200,6,'synthetic')]


def difficulty(features):
    f=validate_online(features)
    return -.8+min(f['question_words']/100,2)+min(f['table_count']/20,1)+.12*f['condition_markers']+.10*f['comparison_markers']+.10*f['time_markers']


def probability(profile,beta):
    x=max(-60,min(60,profile.ability-beta));return 1/(1+math.exp(-x))


def route(policy,features,profiles,*,quality_target=.8):
    f=validate_online(features)
    if policy not in POLICIES or not 0<quality_target<1:raise ValueError('Known policy and probability target required')
    if not profiles or len({p.model_id for p in profiles})!=len(profiles):raise ValueError('Unique model profiles required')
    for p in profiles:
        if p.source not in ('synthetic','measured_out_of_sample') or not p.model_id:raise ValueError('Capability provenance required')
        if any(type(v) not in (int,float) or not math.isfinite(v) for v in (p.ability,p.estimated_latency_ms,p.estimated_cost_units)) or min(p.estimated_latency_ms,p.estimated_cost_units)<0:raise ValueError('Finite profile costs required')
    cheap=min(profiles,key=lambda p:(p.estimated_cost_units,p.model_id));strong=max(profiles,key=lambda p:(p.ability,p.model_id))
    beta=difficulty(f);predicted={p.model_id:probability(p,beta) for p in profiles};verification=None
    if policy=='fixed-cheap':selected=cheap
    elif policy=='fixed-strong':selected=strong
    elif policy=='role-based':selected=strong if f['agent_role'] in ('SQL','Quality') else cheap
    elif policy=='difficulty-aware':selected=strong if beta>.25 else cheap
    elif policy=='irt-based':
        eligible=[p for p in profiles if predicted[p.model_id]>=quality_target]
        selected=min(eligible,key=lambda p:(p.estimated_cost_units,p.model_id)) if eligible else strong
    elif policy=='workflow-aware':selected=strong if f['agent_role'] in ('SQL','Quality') or f['branch_count']>=4 else cheap
    else:
        selected=cheap
        if predicted[cheap.model_id]<quality_target:verification=strong
    return {'policy':policy,'selected_model':selected.model_id,'verification_model':verification.model_id if verification else None,
            'predicted_probability':predicted[selected.model_id],'quality_target_met_by_prediction':predicted[selected.model_id]>=quality_target,
            'estimated_latency_ms':selected.estimated_latency_ms+(verification.estimated_latency_ms if verification else 0),
            'estimated_cost_units':selected.estimated_cost_units+(verification.estimated_cost_units if verification else 0),
            'profile_sources':sorted({p.source for p in profiles}),'irt_difficulty_source':'untrained online-feature heuristic',
            'actual_model_calls':0,'semantic_quality_verified':False,
            'scope':'Selection interface only; verifier selection is not evidence of semantic correctness'}


def validate_observation(record):
    required={'task_id','database_id','role','model_id','prompt_version','execution_correct','semantic_correct',
              'input_tokens','output_tokens','latency_ms','cost','error_type','observation_source'}
    if set(record)!=required:raise ValueError('Exact observation schema required')
    if record['observation_source'] not in ('measured','synthetic'):raise ValueError('Observation provenance required')
    for name in ('execution_correct','semantic_correct'):
        if record[name] is not None and type(record[name]) is not bool:raise ValueError('Correctness is boolean or unknown')
    for name in ('input_tokens','output_tokens'):
        if record[name] is not None and (type(record[name]) is not int or record[name]<0):raise ValueError('Invalid token count')
    for name in ('latency_ms','cost'):
        value=record[name]
        if value is not None and (type(value) not in (int,float) or not math.isfinite(value) or value<0):raise ValueError('Invalid measured cost')
    # Successful execution alone never fills the independent semantic label.
    return record
