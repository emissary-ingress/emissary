package memory

import (
	"context"
	"errors"
	"fmt"
	"io/ioutil"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/datawire/dlib/dlog"
	"github.com/emissary-ingress/emissary/v3/pkg/debug"
)

// The Watch method will check memory usage every 10 seconds and log it if it jumps more than 10Gi
// up or down. Additionally if memory usage exceeds 50% of the cgroup limit, it will log usage every
// minute. Usage is also unconditionally logged before returning. This function only returns if the
// context is canceled.
func (usage *MemoryUsage) Watch(ctx context.Context) {
	dbg := debug.FromContext(ctx)
	memory := dbg.Value("memory")
	memory.Store(usage.ShortString())

	ticker := time.NewTicker(10 * time.Second)
	defer ticker.Stop()

	for {
		select {
		case now := <-ticker.C:
			usage.Refresh(ctx)
			memory.Store(usage.ShortString())
			usage.maybeDo(now, func() {
				dlog.Infoln(ctx, usage.String())
			})
		case <-ctx.Done():
			usage.Refresh(ctx)
			dlog.Infoln(ctx, usage.String())
			return
		}
	}
}

func (m *MemoryUsage) ShortString() string {
	m.mutex.Lock()
	defer m.mutex.Unlock()
	return fmt.Sprintf("%s of %s (%d%%)", m.usage.String(), m.limit.String(), m.percentUsed())
}

// Return true if conditions for action are satisifed. We take action if memory has changed more
// than 10Gi since our previous action. We also take action once per minute if usage is greather
// than 50% of our limit.
func (m *MemoryUsage) shouldDo(now time.Time) bool {
	const jump = 10 * 1024 * 1024
	delta := m.previous - m.usage
	if delta >= jump || delta <= -jump {
		return true
	}

	if m.percentUsed() > 50 && now.Sub(m.lastAction) >= 60*time.Second {
		return true
	}

	return false
}

// Do something if warranted.
func (m *MemoryUsage) maybeDo(now time.Time, f func()) {
	m.mutex.Lock()
	if m.shouldDo(now) {
		m.previous = m.usage
		m.lastAction = now
		m.mutex.Unlock()
		f()
	} else {
		m.mutex.Unlock()
	}
}

// The GetMemoryUsage function returns MemoryUsage info for the entire cgroup.
func GetMemoryUsage(ctx context.Context) *MemoryUsage {
	usage, limit := readUsage(ctx)
	return &MemoryUsage{
		usage:      usage,
		limit:      limit,
		perProcess: readPerProcess(ctx),

		readUsage:      readUsage,
		readPerProcess: readPerProcess,
	}
}

// The MemoryUsage struct to holds memory usage and memory limit information about a cgroup.
type MemoryUsage struct {
	usage      memory
	limit      memory
	perProcess map[int]*ProcessUsage
	previous   memory
	lastAction time.Time

	// these allow mocking for tests
	readUsage      func(context.Context) (memory, memory)
	readPerProcess func(context.Context) map[int]*ProcessUsage

	// Protects the whole structure
	mutex sync.Mutex
}

// The ProcessUsage struct holds per process memory usage information.
type ProcessUsage struct {
	Pid     int
	Cmdline []string
	Usage   memory

	// This is zero if the process is still running. If the process has exited, this counts how many
	// refreshes have happened. We GC after 10 refreshes.
	RefreshesSinceExit int
}

type memory int64

// Pretty print memory in gigabytes.
func (m memory) String() string {
	if m == unlimited {
		return "Unlimited"
	} else {
		const GiB = 1024 * 1024 * 1024
		return fmt.Sprintf("%.2fGi", float64(m)/GiB)
	}
}

// The MemoryUsage.Refresh method updates memory usage information.
func (m *MemoryUsage) Refresh(ctx context.Context) {
	m.mutex.Lock()
	defer m.mutex.Unlock()

	usage, limit := m.readUsage(ctx)
	m.usage = usage
	m.limit = limit

	// GC process memory info that has been around for more than 10 refreshes.
	for pid, usage := range m.perProcess {
		if usage.RefreshesSinceExit > 10 {
			// It's old, let's delete it.
			delete(m.perProcess, pid)
		} else {

			// Increment the count in case the process has exited. If the process is still running,
			// this whole entry will get overwritted with a new one in the loop that follows this
			// one.
			usage.RefreshesSinceExit += 1
		}
	}

	for pid, usage := range m.readPerProcess(ctx) {
		// Overwrite any old process info with new/updated process info.
		m.perProcess[pid] = usage
	}
}

// If there is no cgroups memory limit then the value in
// /sys/fs/cgroup/memory/memory.limit_in_bytes will be math.MaxInt64 rounded down to
// the nearest pagesize. We calculate this number so we can detect if there is no memory limit.
var unlimited memory = (memory(math.MaxInt64) / memory(os.Getpagesize())) * memory(os.Getpagesize())

// Pretty print a summary of memory usage suitable for logging.
func (m *MemoryUsage) String() string {
	m.mutex.Lock()
	defer m.mutex.Unlock()

	var msg strings.Builder
	if m.limit == unlimited {
		msg.WriteString(fmt.Sprintf("Memory Usage %s", m.usage.String()))
	} else {
		msg.WriteString(fmt.Sprintf("Memory Usage %s (%d%%)", m.usage.String(), m.percentUsed()))
	}

	pids := make([]int, 0, len(m.perProcess))
	for pid := range m.perProcess {
		pids = append(pids, pid)
	}

	sort.Ints(pids)

	for _, pid := range pids {
		usage := m.perProcess[pid]
		msg.WriteString("\n  ")
		msg.WriteString(usage.String())
	}

	return msg.String()
}

// Pretty print a summary of process memory usage.
func (pu ProcessUsage) String() string {
	status := ""
	if pu.RefreshesSinceExit > 0 {
		status = " (exited)"
	}
	return fmt.Sprintf("  PID %d, %s%s: %s", pu.Pid, pu.Usage.String(), status, strings.Join(pu.Cmdline, " "))
}

// The MemoryUsage.PercentUsed method returns memory usage as a percentage of memory limit.
func (m *MemoryUsage) PercentUsed() int {
	m.mutex.Lock()
	defer m.mutex.Unlock()
	return m.percentUsed()
}

// This the same as PercentUsed() but not protected by a lock so we can use it form places where we
// already have the lock.
func (m *MemoryUsage) percentUsed() int {
	return int(float64(m.usage) / float64(m.limit) * 100)
}

// The GetCmdline helper returns the command line for a pid. If the pid does not exist or we don't
// have access to read /proc/<pid>/cmdline, then it returns the empty string.
func GetCmdline(ctx context.Context, pid int) []string {
	bytes, err := os.ReadFile(fmt.Sprintf("/proc/%d/cmdline", pid))
	if err != nil {
		if errors.Is(err, os.ErrPermission) || errors.Is(err, os.ErrNotExist) {
			// Don't complain if we don't have permission or the info doesn't exist.
			return nil
		}
		dlog.Errorf(ctx, "couldn't access cmdline for %d: %v", pid, err)
		return nil
	}
	return strings.Split(strings.TrimSuffix(string(bytes), "\n"), "\x00")
}

// Helper to read the usage and limit for the cgroup.
func readUsage(ctx context.Context) (memory, memory) {
	return readCgroupUsage(ctx, "/sys/fs/cgroup")
}

// The readCgroupUsage helper reads the usage and limit from the cgroup filesystem mounted at root.
// A node can have both cgroup versions mounted, but the memory controller only ever belongs to one
// of them, so v2 is used only if the v1 memory controller isn't there.
func readCgroupUsage(ctx context.Context, root string) (memory, memory) {
	usage, limit, err := readUsageV1(filepath.Join(root, "memory"))
	if errors.Is(err, os.ErrNotExist) {
		usage, limit, err = readUsageV2(root)
	}
	// Don't complain if we don't have permission or the info doesn't exist.
	if err != nil && !errors.Is(err, os.ErrPermission) && !errors.Is(err, os.ErrNotExist) {
		dlog.Errorf(ctx, "couldn't access memory usage: %v", err)
	}
	return usage, limit
}

// The readUsageV1 helper reads the usage and limit from a cgroup v1 memory controller directory.
func readUsageV1(dir string) (memory, memory, error) {
	limit, err := readMemory(filepath.Join(dir, "memory.limit_in_bytes"))
	if err != nil {
		return 0, unlimited, err
	}

	stats, err := readMemoryStat(filepath.Join(dir, "memory.stat"))
	if err != nil {
		return 0, limit, err
	}

	return stats.used(), limit, nil
}

// The readUsageV2 helper reads the usage and limit from a cgroup v2 directory.
func readUsageV2(dir string) (memory, memory, error) {
	limit, err := readMemory(filepath.Join(dir, "memory.max"))
	if err != nil {
		return 0, unlimited, err
	}

	stats, err := readMemoryStat(filepath.Join(dir, "memory.stat"))
	if err != nil {
		return 0, limit, err
	}

	// Swap usage isn't in the v2 memory.stat, and its file is missing if swap accounting is off.
	swap, err := readMemory(filepath.Join(dir, "memory.swap.current"))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return stats.used(), limit, err
	}
	stats.Swap = uint64(swap)

	return stats.used(), limit, nil
}

// Read an int64 from a file and convert it to memory. The value "max" is how cgroup v2 spells
// unlimited.
func readMemory(fpath string) (memory, error) {
	contentAsB, err := os.ReadFile(fpath)
	if err != nil {
		return 0, err
	}
	contentAsStr := strings.TrimSuffix(string(contentAsB), "\n")
	if contentAsStr == "max" {
		return unlimited, nil
	}
	m, err := strconv.ParseInt(contentAsStr, 10, 64)
	return memory(m), err
}

// The readPerProcess helper returns a map containing memory usage used for each process in the cgroup.
func readPerProcess(ctx context.Context) map[int]*ProcessUsage {
	result := map[int]*ProcessUsage{}

	files, err := ioutil.ReadDir("/proc")
	if err != nil {
		dlog.Errorf(ctx, "could not access memory info: %v", err)
		return nil
	}

	for _, file := range files {
		if !file.IsDir() {
			continue
		}

		pid, err := strconv.Atoi(file.Name())
		if err != nil {
			continue
		}

		bytes, err := os.ReadFile(fmt.Sprintf("/proc/%d/smaps_rollup", pid))
		if err != nil {
			if errors.Is(err, os.ErrPermission) || errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ESRCH) {
				// Don't complain if we don't have permission or the info doesn't exist.
				continue
			}
			dlog.Errorf(ctx, "couldn't access usage for %d: %v", pid, err)
			continue
		}

		parts := strings.Fields(string(bytes))
		rssStr := ""
		for idx, field := range parts {
			if field == "Rss:" {
				rssStr = parts[idx+1]
			}
		}
		if rssStr == "" {
			continue
		}
		rss, err := strconv.ParseUint(rssStr, 10, 64)
		if err != nil {
			dlog.Errorf(ctx, "couldn't parse %s: %v", rssStr, err)
			continue
		}
		rss = rss * 1024
		result[pid] = &ProcessUsage{pid, GetCmdline(ctx, pid), memory(rss), 0}
	}

	return result
}

type memoryStat struct {
	Rss   uint64 // rss field (v1) or anon field (v2)
	Swap  uint64 // swap field (v1 only)
	Shmem uint64 // shmem field
}

// The used method returns the memory that the kernel can't reclaim just by dropping page cache. File
// cache is left out because the kernel evicts it before resorting to the OOMKiller, so it says
// nothing about how close we are to the limit. The exception is shmem (tmpfs and shared memory),
// which the kernel accounts as cache but can't drop.
func (s memoryStat) used() memory {
	return memory(s.Rss + s.Swap + s.Shmem)
}

func readMemoryStat(fpath string) (memoryStat, error) {
	bytes, err := os.ReadFile(fpath)
	if err != nil {
		return memoryStat{}, err
	}

	return parseMemoryStat(string(bytes))
}

func parseMemoryStat(content string) (memoryStat, error) {
	result := memoryStat{}
	lines := strings.Split(content, "\n")
	for _, line := range lines {
		line = strings.TrimSuffix(line, "\n")
		parts := strings.Fields(line)
		if len(parts) != 2 {
			continue
		}

		n, err := strconv.ParseUint(parts[1], 10, 64)
		if err != nil {
			return result, err
		}

		switch parts[0] {
		case "rss", "anon":
			result.Rss = n
		case "swap":
			result.Swap = n
		case "shmem":
			result.Shmem = n
		}
	}
	return result, nil
}
