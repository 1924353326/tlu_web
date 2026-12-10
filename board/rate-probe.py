import mmap, os, struct, time
STS = 0xA0
def main():
    f = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    m = mmap.mmap(f, 0x1000, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=0x40000000)
    def rd(n):
        return struct.unpack_from("<I", m, STS + 4 * n)[0]
    def rd64(lo):
        a = rd(lo); b = rd(lo + 1)
        return (b << 32) | a
    print("t_s   ch0_raw      ch0_delta   ch0_rate    fifo  pre_delta")
    prev = rd(20); prevpre = rd(29); prevt = time.time()
    for i in range(6):
        time.sleep(0.7)
        now = rd(20); pre = rd(29); t = time.time()
        dt = t - prevt
        d = (now - prev) & 0xFFFFFFFF
        dp = (pre - prevpre) & 0xFFFFFFFF
        print("  %.2f  %10d  %10d  %10.0f  %4d  %10d" % (t - prevt, now, d, d / dt, rd(13), dp))
        prev, prevpre, prevt = now, pre, t
main()
