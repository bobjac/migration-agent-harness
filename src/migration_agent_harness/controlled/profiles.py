"""Explicit profiles, no inherited GPT pricing for other deployments."""
from dataclasses import dataclass
from urllib.parse import urlsplit
import math
import threading
import time


@dataclass(frozen=True)
class ModelProfile:
    deployment: str
    provider: str
    endpoint: str
    wire_api: str | None
    scope: str = 'https://ai.azure.com/.default'
    input_rate: float | None = None
    output_rate: float | None = None
    cache_semantics: str = 'unknown'
    reasoning_effort: str | None = None
    pricing_source: str | None = None
    cache_read_rate: float | None = None
    cache_write_rate: float | None = None
    billing_semantics_verified: bool = False
    required_tools: tuple = ('view', 'edit', 'build_migration')
    model_identity: str | None = None
    auth_mechanism: str = 'azure_entra_bearer'

    def __post_init__(self):
        u = urlsplit(self.endpoint)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.query or u.fragment or u.port not in (None,443):
            raise ValueError('Invalid HTTPS endpoint')
        if not u.hostname.endswith(('.openai.azure.com','.services.ai.azure.com','.cognitiveservices.azure.com')):
            raise ValueError('Only reviewed Azure model hosts allowed')
        if self.provider not in ('openai','anthropic','azure') or not self.deployment or 'router' in self.deployment.lower() or self.deployment.lower()=='auto':
            raise ValueError('Explicit deployment/provider required')
        if self.provider == "openai" and u.path.rstrip("/") != "/openai/v1":
            raise ValueError("Expected Foundry OpenAI-compatible /openai/v1 endpoint")
        if self.provider == "anthropic" and (not u.hostname.endswith(".services.ai.azure.com") or u.path.rstrip("/") != "/anthropic"):
            raise ValueError("Expected Foundry Anthropic base URL ending in /anthropic")
        if self.provider in ('openai','azure') and self.wire_api not in ('responses','completions'):
            raise ValueError('Explicit OpenAI protocol required')
        if self.provider=='anthropic' and self.wire_api is not None:
            raise ValueError('Anthropic native profile must omit OpenAI wire_api')
        if self.auth_mechanism != 'azure_entra_bearer':
            raise ValueError('This lab only permits Entra bearer authentication')
        if tuple(self.required_tools) != ('view','edit','build_migration'):
            raise ValueError('Required capability contract cannot be weakened')
        if self.scope != 'https://ai.azure.com/.default':
            raise ValueError('Unexpected model token audience')
        if (self.input_rate is None) != (self.output_rate is None):
            raise ValueError("Set both rate values or neither")
        if self.cache_semantics not in ("unknown","uncached_scenario","input_includes_cache_read","input_excludes_cache_read_and_write"):
            raise ValueError("Unsupported cache accounting semantics")
        if self.billing_semantics_verified and self.cache_semantics in ("unknown","uncached_scenario"):
            raise ValueError("A scenario is not verified billing semantics")
        for r in (self.input_rate,self.output_rate,self.cache_read_rate,self.cache_write_rate):
            if r is not None and (not math.isfinite(r) or r<0):
                raise ValueError('Invalid rate')

    def options(self, bearer):
        p = dict(name='byok',type=self.provider,base_url=self.endpoint,bearer_token_provider=bearer)
        if self.wire_api is not None:
            p['wire_api']=self.wire_api
        return {'default_provider':'byok','providers':[p]}

    def usage(self, records):
        valid = bool(records) and all(type(r.get(k)) is int and r[k]>=0 for r in records for k in ('input_tokens','output_tokens'))
        a,b = (sum(r[k] for r in records) for k in ('input_tokens','output_tokens')) if valid else (None,None)
        def total_if_reported(key):
            return sum(r[key] for r in records) if records and all(type(r.get(key)) is int and r[key]>=0 for r in records) else None
        reads,writes=total_if_reported('cache_read_tokens'),total_if_reported('cache_write_tokens')
        cost=None
        estimate_type='unknown'
        if valid and self.input_rate is not None and self.output_rate is not None and self.pricing_source:
            if self.cache_semantics=='uncached_scenario':
                cost=(a*self.input_rate+b*self.output_rate)/1e6
                estimate_type='illustrative_uncached_reported_tokens'
            elif self.billing_semantics_verified and self.cache_semantics=='input_includes_cache_read' and self.cache_read_rate is not None and reads is not None and all(r['cache_read_tokens']<=r['input_tokens'] for r in records):
                cost=((a-reads)*self.input_rate+reads*self.cache_read_rate+b*self.output_rate)/1e6
                estimate_type='verified_semantics_rate_estimate'
            elif self.billing_semantics_verified and self.cache_semantics=='input_excludes_cache_read_and_write' and self.cache_read_rate is not None and self.cache_write_rate is not None and reads is not None and writes is not None:
                cost=(a*self.input_rate+reads*self.cache_read_rate+writes*self.cache_write_rate+b*self.output_rate)/1e6
                estimate_type='verified_semantics_rate_estimate'
        return dict(input_tokens=a,output_tokens=b,observed_usage_events=len(records),
                    reported_cache_read_tokens=reads,reported_cache_write_tokens=writes,
                    estimated_model_usd=cost, estimate_type=estimate_type,
                    billed_usd=None,cache_semantics=self.cache_semantics)



class CachedCredential:
    """Scope/argument-specific cache with serialized refresh. Never print tokens."""
    def __init__(self, inner, *, skew=120, clock=time.time):
        self.inner, self.skew, self.clock = inner, skew, clock
        self.lock = threading.Lock()
        self.cache = {}

    def get_token(self,*scopes,**kwargs):
        key = (scopes,tuple(sorted((k,repr(v)) for k,v in kwargs.items())))
        with self.lock:
            token = self.cache.get(key)
            if token is None or token.expires_on <= self.clock()+self.skew:
                token = self.inner.get_token(*scopes,**kwargs)
                self.cache[key]=token
            return token

    def close(self):
        with self.lock:
            self.cache.clear()
            self.inner.close()
