-- Sliding window counter, atomic. O(1) memory per key: two fixed buckets.
-- estimate = previous bucket * the part of it still inside the window + current bucket
-- KEYS[1] = prefix for one policy and one user/IP (or the whole site)
-- ARGV    = limit, window in ms
-- Returns {allowed (1/0), previous bucket, current bucket (after this request), ms into the current bucket}
-- (Bucket keys are derived from KEYS[1]: fine on a non-clustered Redis.)
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])

local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local idx = math.floor(now / window)
local elapsed = now - idx * window
local cur_key = key .. ':' .. idx

local cur = tonumber(redis.call('GET', cur_key) or '0')
local prev = tonumber(redis.call('GET', key .. ':' .. (idx - 1)) or '0')
local estimate = prev * ((window - elapsed) / window) + cur

local allowed = 0
if estimate < limit then
  cur = redis.call('INCR', cur_key)
  redis.call('PEXPIRE', cur_key, window * 2)
  allowed = 1
end
return {allowed, prev, cur, elapsed}
