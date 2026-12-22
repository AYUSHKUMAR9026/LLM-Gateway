"""Atomic scripts. Injected time is supplied only by tests; production uses Redis TIME."""

JUDGE_RATE = """
local clock=redis.call('TIME')
local now=tonumber(ARGV[3]) or tonumber(clock[1])+tonumber(clock[2])/1000000
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now-60)
if redis.call('ZCARD',KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('ZADD',KEYS[1],now,ARGV[2])
redis.call('EXPIRE',KEYS[1],61)
return 1
"""

RATE = """
local clock = redis.call('TIME')
local now = tonumber(ARGV[1]) or (tonumber(clock[1]) + tonumber(clock[2])/1000000)
local mode = ARGV[2]
local reservation = KEYS[5]
local amount = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local values = {}
local remaining = {}
local failure = 0
local retry = 0
if mode == 'finish' then
    local original = redis.call('GET', reservation)
    if not original then return {1} end
    amount = amount - tonumber(original)
end
for i=1,4 do
    local limit = tonumber(ARGV[4+i])
    local capacity = tonumber(ARGV[8+i])
    if limit > 0 then
        local old = redis.call('HMGET', KEYS[i], 'tokens', 'time')
        local tokens = math.min(capacity, (tonumber(old[1]) or capacity)
            + math.max(0, now - (tonumber(old[2]) or now))*limit/60)
        local cost = (i == 1 or i == 3) and 1 or amount
        if mode == 'replay' then cost = 0 end
        if mode == 'finish' and (i == 1 or i == 3) then cost = 0 end
        values[i] = math.min(capacity, tokens - cost)
        if mode ~= 'finish' and mode ~= 'replay' and tokens < cost then
            local wait = (cost - tokens)*60/limit
            if wait > retry then failure = i; retry = wait end
        end
        remaining[i] = {limit, math.floor(math.max(0, values[i])),
            math.ceil(math.max(0, capacity-values[i])*60/limit)}
    else
        remaining[i] = {0, 0, 0}
    end
end
if failure > 0 then return {0, failure, math.ceil(retry), remaining} end
if mode == 'check' or mode == 'replay' then return {1, 0, 0, remaining} end
for i=1,4 do
    if values[i] then
        redis.call('HSET', KEYS[i], 'tokens', tostring(values[i]), 'time', tostring(now))
        local refill = math.ceil(math.max(0,tonumber(ARGV[8+i])-values[i])*60/tonumber(ARGV[4+i]))
        redis.call('EXPIRE', KEYS[i], math.max(ttl,refill+60))
    end
end
if mode == 'finish' then
    redis.call('DEL', reservation)
else
    redis.call('SET', reservation, amount, 'EX', ttl)
end
return {1, 0, 0, remaining}
"""

# Exact nonnegative integer string operations. Redis HINCRBY supplies signed 64-bit addition;
# its Lua numeric return is deliberately discarded. Never tonumber() a currency amount.
MONEY = """
local function norm(a) return (string.gsub(a, '^0+', '') == '') and '0'
    or string.gsub(a, '^0+', '') end
local function ge(a,b)
    a=norm(a); b=norm(b)
    if #a ~= #b then return #a > #b end
    return a >= b
end
local function add(a,b)
    local out=''; local carry=0; local i=#a; local j=#b
    while i>0 or j>0 or carry>0 do
        local n=(i>0 and tonumber(string.sub(a,i,i)) or 0)
            +(j>0 and tonumber(string.sub(b,j,j)) or 0)+carry
        out=tostring(n%10)..out; carry=math.floor(n/10); i=i-1; j=j-1
    end
    return norm(out)
end
"""

BUDGET = (
    MONEY
    + """
local counter=KEYS[1]; local reservations=KEYS[2]; local expiry=KEYS[3]
local completed=KEYS[4]; local events=KEYS[5]
local mode=ARGV[1]; local id=ARGV[2]; local amount=ARGV[3]
local budget=ARGV[4]; local hard=ARGV[5]; local ttl=tonumber(ARGV[6])
local function emit(name,spend)
    if redis.call('HSETNX',events,name,spend..'|'..budget)==1 then
        redis.call('DEL',KEYS[6])
    end
end
local clock=redis.call('TIME')
local now=tonumber(ARGV[7]) or tonumber(clock[1])
if redis.call('EXISTS',counter)==0 then return {'missing'} end
local expired=redis.call('ZRANGEBYSCORE',expiry,'-inf',now,'LIMIT',0,1000)
for _,request in ipairs(expired) do
    local old=redis.call('HGET',reservations,request)
    if old then
        if old ~= '0' then redis.call('HINCRBY',counter,'reserved','-'..old) end
        redis.call('HDEL',reservations,request)
    end
    redis.call('ZREM',expiry,request)
end
local function total()
    return add(redis.call('HGET',counter,'spend') or '0',
        redis.call('HGET',counter,'reserved') or '0')
end
local blocked=false
if mode=='reserve' and not redis.call('HGET',reservations,id)
    and not redis.call('HGET',completed,id) then
    if hard=='1' and ge(total(),budget) then
        blocked=true
        emit('hard_block_started:',total())
    else
        redis.call('HINCRBY',counter,'reserved',amount)
        redis.call('HSET',reservations,id,amount)
        redis.call('ZADD',expiry,now+tonumber(ARGV[8]),id)
    end
elseif mode=='finish' and not redis.call('HGET',completed,id) then
    local old=redis.call('HGET',reservations,id)
    if old then
        if old ~= '0' then redis.call('HINCRBY',counter,'reserved','-'..old) end
        redis.call('HDEL',reservations,id)
        redis.call('ZREM',expiry,id)
    end
    redis.call('HINCRBY',counter,'spend',amount)
    redis.call('HSET',completed,id,'1')
elseif mode=='pending' then
    if not redis.call('HGET',completed,id) then redis.call('HSET',completed,id,'pending') end
elseif (mode=='ack_db' or mode=='charge_pending')
    and redis.call('HGET',completed,id)=='pending' then
    local old=redis.call('HGET',reservations,id)
    if old then
        if old~='0' then redis.call('HINCRBY',counter,'reserved','-'..old) end
        redis.call('HDEL',reservations,id); redis.call('ZREM',expiry,id)
    end
    if mode=='charge_pending' then redis.call('HINCRBY',counter,'spend',amount) end
    redis.call('HSET',completed,id,'1')
elseif mode=='adjust' then
    -- Drift is recorded, never blindly lowered to a best-effort database sum.
    emit('reconciled_adjustment:',total())
    local spend=redis.call('HGET',counter,'spend') or '0'
    if ge(amount,spend) then redis.call('HSET',counter,'spend',amount) end
end
local used=total(); local state='ok'
for i=9,#ARGV,2 do
    if ge(used,ARGV[i+1]) then
        state='warning'
        emit('warning:'..ARGV[i],used)
    end
end
if ge(used,budget) then
    state='exceeded'; emit('exceeded:',used)
end
redis.call('HSET',counter,'state',state)
for _,key in ipairs(KEYS) do redis.call('EXPIRE',key,ttl) end
return {blocked and 'blocked' or 'ok',redis.call('HGET',counter,'spend') or '0',
    redis.call('HGET',counter,'reserved') or '0',state}
"""
)

INITIALIZE = """
if redis.call('GET',KEYS[2]) ~= ARGV[1] then return 0 end
if redis.call('EXISTS',KEYS[1])==0 then
    redis.call('HSET',KEYS[1],'spend',ARGV[2],'reserved','0','state','ok')
    for _,amount in ipairs(redis.call('HVALS',KEYS[3])) do
        redis.call('HINCRBY',KEYS[1],'reserved',amount)
    end
    redis.call('EXPIRE',KEYS[1],ARGV[3])
end
redis.call('DEL',KEYS[2]); return 1
"""

ACQUIRE = """
if redis.call('EXISTS',KEYS[1])==1 then return 2 end
if redis.call('SET',KEYS[2],ARGV[1],'NX','PX',30000) then return 1 end
return 0
"""

RELEASE_REBUILD = """
if redis.call('GET',KEYS[1]) == ARGV[1] then
    return redis.call('DEL',KEYS[1])
end
return 0
"""

OUTBOX_READ = """
if redis.call('EXISTS',KEYS[2])==1 then return {} end
return redis.call('HGETALL',KEYS[1])
"""

OUTBOX_ACK = """
if redis.call('HLEN',KEYS[1]) ~= tonumber(ARGV[1]) then return 0 end
redis.call('SET',KEYS[2],'1','EX',ARGV[2]); return 1
"""

REAP = """
if redis.call('EXISTS',KEYS[1])==0 then return 0 end
local clock=redis.call('TIME')
local now=tonumber(ARGV[1]) or (tonumber(clock[1])+tonumber(clock[2])/1000000)
local requests=redis.call('ZRANGEBYSCORE',KEYS[3],'-inf',now,'LIMIT',0,1000)
for _,id in ipairs(requests) do
    local amount=redis.call('HGET',KEYS[2],id)
    if amount then
        if amount ~= '0' then redis.call('HINCRBY',KEYS[1],'reserved','-'..amount) end
        redis.call('HDEL',KEYS[2],id)
    end
    redis.call('ZREM',KEYS[3],id)
end
return #requests
"""

# Both existing algorithms run within one Redis transaction and one cluster hash slot.
_FUNCTIONS = (
    "local function rate(KEYS,ARGV)\n"
    + RATE
    + "\nend\n"
    + "local function budget(KEYS,ARGV)\n"
    + BUDGET
    + "\nend\n"
)
COMBINED = (
    _FUNCTIONS
    + """
local rates={}; local budgets={}; local rk={}; local bk={}
for i=1,5 do rk[i]=KEYS[i] end
for i=6,11 do bk[i-5]=KEYS[i] end
for i=4,15 do rates[i-3]=ARGV[i] end
for i=16,#ARGV do budgets[i-15]=ARGV[i] end
local has_rate=ARGV[2]=='1'; local has_budget=ARGV[3]=='1'
local settled_rate=KEYS[12]
if has_budget and redis.call('EXISTS',bk[1])==0 then return {'missing'} end
local r={1,0,0,{{0,0,0},{0,0,0},{0,0,0},{0,0,0}}}
if ARGV[1]=='reserve' then
    -- A lost reply may leave a live hold. Return its admission without debiting again.
    local rate_held=has_rate and redis.call('EXISTS',rk[5])==1
    if (has_budget and redis.call('HEXISTS',bk[4],budgets[2])==1)
        or (has_rate and not has_budget and redis.call('EXISTS',settled_rate)==1) then
        return {'settled',r,{}}
    end
    rates[2]=rate_held and 'replay' or 'check'
    if has_rate then r=rate(rk,rates) end
    if r[1]==0 then return {'rate_limited',r,{}} end
    local b={}
    if has_budget then
        b=budget(bk,budgets)
        if b[1]=='blocked' then return {'blocked',r,b} end
    end
    rates[2]='reserve'
    if has_rate and not rate_held then r=rate(rk,rates) end
    return {'ok',r,b}
else
    if has_rate then
        r=rate(rk,rates)
        -- A rate-only admission has no budget settlement marker.
        if not has_budget and #r>1 then redis.call('SET',settled_rate,'1','EX',rates[4]) end
    end
    local b={}
    if has_budget then b=budget(bk,budgets) end
    if ARGV[1]=='pending' and has_budget
        and redis.call('HGET',bk[4],budgets[2])=='pending' then return {'pending',r,b} end
    return {'ok',r,b}
end
"""
)

# Escalation uses the original request's reservation. Check every limit before
# modifying either rate buckets or budget; a refusal leaves both unchanged.
TOP_UP = (
    _FUNCTIONS
    + MONEY
    + """
local rk={}; local bk={}; local rates={}; local budget={}
for i=1,5 do rk[i]=KEYS[i] end
for i=6,11 do bk[i-5]=KEYS[i] end
for i=4,15 do rates[i-3]=ARGV[i] end
for i=16,#ARGV do budget[i-15]=ARGV[i] end
local has_rate=ARGV[2]=='1'; local has_budget=ARGV[3]=='1'
local original=redis.call('GET',rk[5])
if has_rate and not original then return {'expired'} end
local prior=redis.call('HGET',bk[2],budget[2])
if has_budget and (not prior or redis.call('EXISTS',bk[1])==0) then
    return {'expired'}
end
rates[2]='check'
local r={1}
if has_rate then r=rate(rk,rates) end
if r[1]==0 then return {'rate_limited',r} end
if has_budget and budget[5]=='1' then
    local total=add(redis.call('HGET',bk[1],'spend') or '0',
        redis.call('HGET',bk[1],'reserved') or '0')
    local projected=add(total,budget[3])
    if ge(total,budget[4]) or (ge(projected,budget[4]) and projected~=budget[4]) then
        return {'budget_exhausted'}
    end
end
if has_rate then
    rates[2]='reserve'; r=rate(rk,rates)
    redis.call('SET',rk[5],tonumber(original)+tonumber(rates[3]),'EX',rates[4])
end
if has_budget then
    redis.call('HINCRBY',bk[1],'reserved',budget[3])
    redis.call('HSET',bk[2],budget[2],add(prior,budget[3]))
end
return {'ok',r}
"""
)
