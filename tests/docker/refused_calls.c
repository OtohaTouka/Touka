/* 小型的 strace：跑一條指令，記下它和它開出來的每個行程被系統拒絕的呼叫。
 *
 * 映像裡沒有 strace，執行器又沒有外網，所以瀏覽器開不起來時由 browser_check.py 在專案資料夾裡編譯這一支。
 * 用法：refused_calls <幾秒後放棄> <報告檔> <指令> [參數…]；離開的狀態就是那條指令的狀態。
 * 報告一行一件，同樣的只寫一次：「行程名 呼叫(對象) = 錯誤」與「行程名 signal N」。
 * 被追蹤的指令會慢很多：這裡只看它被拒絕了什麼，不看它來不來得及。
 */
#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ptrace.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define GET_SYSCALL_INFO 0x420e /* PTRACE_GET_SYSCALL_INFO */
#define INFO_ENTRY 1
#define INFO_EXIT 2
#define TEXT 256
#define LINES 400
#define SLOTS 4096

/* 核心 struct ptrace_syscall_info 的擺法；進入時 word[0] 是呼叫編號、後面六個是參數，
 * 離開時 word[0] 是回傳值、word[1] 的最低位元組是「有沒有出錯」。 */
struct info {
    uint8_t op;
    uint8_t pad[3];
    uint32_t arch;
    uint64_t instruction, stack;
    uint64_t word[8];
};

/* what：第幾個參數是路徑；SOCKET_ADDRESS 是第二個參數為 sockaddr；沒有對象就印前兩個參數。 */
enum { SOCKET_ADDRESS = -2, NUMBERS = -1 };
struct call {
    long number;
    const char *name;
    int what;
};
#define CALL(name, what) {SYS_##name, #name, what}

static const struct call calls[] = {
#ifdef SYS_open
    CALL(open, 0), CALL(stat, 0), CALL(lstat, 0), CALL(access, 0), CALL(readlink, 0),
    CALL(mkdir, 0), CALL(rmdir, 0), CALL(unlink, 0), CALL(rename, 0), CALL(link, 0),
    CALL(symlink, 1), CALL(chmod, 0), CALL(creat, 0), CALL(fork, NUMBERS), CALL(vfork, NUMBERS),
    CALL(inotify_init, NUMBERS), CALL(memfd_create, 0),
#endif
    CALL(openat, 1), CALL(openat2, 1), CALL(statx, 1), CALL(faccessat, 1), CALL(faccessat2, 1),
    CALL(readlinkat, 1), CALL(mkdirat, 1), CALL(unlinkat, 1), CALL(renameat2, 1), CALL(linkat, 1),
    CALL(symlinkat, 2), CALL(fchmodat, 1), CALL(fchownat, 1), CALL(utimensat, 1), CALL(statfs, 0),
    CALL(truncate, 0), CALL(execve, 0), CALL(execveat, 1), CALL(chdir, 0), CALL(chroot, 0),
    CALL(mknodat, 1), CALL(inotify_add_watch, 1), CALL(getxattr, 0), CALL(mount, 1),
    CALL(umount2, 0), CALL(connect, SOCKET_ADDRESS), CALL(bind, SOCKET_ADDRESS),
    CALL(socket, NUMBERS), CALL(socketpair, NUMBERS), CALL(sendto, NUMBERS),
    CALL(sendmsg, NUMBERS), CALL(setsockopt, NUMBERS), CALL(getsockopt, NUMBERS),
    CALL(clone, NUMBERS), CALL(clone3, NUMBERS), CALL(unshare, NUMBERS), CALL(setns, NUMBERS),
    CALL(ptrace, NUMBERS), CALL(prctl, NUMBERS), CALL(prlimit64, NUMBERS), CALL(seccomp, NUMBERS),
    CALL(kill, NUMBERS), CALL(tgkill, NUMBERS), CALL(setpgid, NUMBERS), CALL(setsid, NUMBERS),
    CALL(setpriority, NUMBERS), CALL(sched_setscheduler, NUMBERS), CALL(sched_setattr, NUMBERS),
    CALL(sched_setaffinity, NUMBERS), CALL(ioprio_set, NUMBERS), CALL(mlock, NUMBERS),
    CALL(mmap, NUMBERS), CALL(mprotect, NUMBERS), CALL(ioctl, NUMBERS), CALL(fcntl, NUMBERS),
    CALL(fallocate, NUMBERS), CALL(ftruncate, NUMBERS), CALL(process_vm_readv, NUMBERS),
    CALL(pidfd_open, NUMBERS), CALL(pidfd_getfd, NUMBERS), CALL(kcmp, NUMBERS),
    CALL(userfaultfd, NUMBERS), CALL(perf_event_open, NUMBERS), CALL(io_uring_setup, NUMBERS),
    CALL(bpf, NUMBERS), CALL(keyctl, NUMBERS), CALL(add_key, NUMBERS), CALL(request_key, NUMBERS),
};

static struct slot {
    pid_t thread;
    uint64_t word[8];
} slots[SLOTS];
static char lines[LINES][2 * TEXT];
static int written;
static FILE *report;

static void add(const char *line)
{
    for (int i = 0; i < written; i++)
        if (!strcmp(lines[i], line))
            return;
    if (written == LINES)
        return;
    snprintf(lines[written++], sizeof lines[0], "%s", line);
    fprintf(report, "%s\n", line);
    fflush(report); /* 時間到就整支被殺：已經看到的要留得下來 */
    if (written == LINES) {
        fputs("(more)\n", report);
        fflush(report);
    }
}

static void name_of(pid_t thread, char *name, int size)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/comm", (int)thread);
    FILE *file = fopen(path, "r");
    if (!file || !fgets(name, size, file))
        snprintf(name, size, "?");
    if (file)
        fclose(file);
    name[strcspn(name, "\n")] = 0;
}

/* 從被追蹤的行程讀 size - 1 個位元組，讀不到就停；text 結尾補 0。 */
static void peek(pid_t thread, uint64_t address, char *text, int size)
{
    int got = 0;
    while (got < size - 1) {
        errno = 0;
        long word = ptrace(PTRACE_PEEKDATA, thread, (void *)(uintptr_t)(address + got), 0);
        if (errno)
            break;
        for (int i = 0; i < (int)sizeof word && got < size - 1; i++)
            text[got++] = ((char *)&word)[i];
        if (memchr(&word, 0, sizeof word) && got > 8)
            break; /* 路徑到這裡結束；前 8 個位元組以內可能是 sockaddr 的開頭 */
    }
    memset(text + got, 0, size - got);
}

static void describe(pid_t thread, const struct call *call, const uint64_t *word, char *text, int size)
{
    char raw[TEXT];
    int what = call ? call->what : NUMBERS;
    if (what >= 0) {
        peek(thread, word[1 + what], raw, sizeof raw);
        snprintf(text, size, "%s", raw);
        return;
    }
    if (what == SOCKET_ADDRESS) {
        peek(thread, word[2], raw, sizeof raw);
        int family = (uint8_t)raw[0] | (uint8_t)raw[1] << 8;
        if (family == 1) /* AF_UNIX；開頭是 0 的是抽象名稱 */
            snprintf(text, size, "unix %s%.107s", raw[2] ? "" : "@", raw[2] ? raw + 2 : raw + 3);
        else
            snprintf(text, size, "family %d", family);
        return;
    }
    snprintf(text, size, "%#llx, %#llx", (unsigned long long)word[1], (unsigned long long)word[2]);
}

static int refused(long number, int error)
{
    switch (error) {
    case EPERM: case EACCES: case EROFS: case ENOSYS: case ENOMEM: case ENOSPC: case EMFILE:
    case EAFNOSUPPORT: case EPROTONOSUPPORT:
    case EXDEV: /* Landlock 不准搬到別的資料夾時回的是這個 */
        return 1;
    case EAGAIN: /* 只有開行程時代表超過上限，別的呼叫常常這樣回 */
        return number == SYS_clone || number == SYS_clone3;
    default:
        return 0;
    }
}

static void at_syscall(pid_t thread)
{
    struct info info;
    memset(&info, 0, sizeof info);
    if (ptrace((enum __ptrace_request)GET_SYSCALL_INFO, thread, (void *)sizeof info, &info) <= 0)
        return;
    struct slot *slot = &slots[thread % SLOTS];
    if (info.op == INFO_ENTRY) {
        slot->thread = thread;
        memcpy(slot->word, info.word, sizeof slot->word);
        return;
    }
    if (info.op != INFO_EXIT || slot->thread != thread || !(info.word[1] & 0xff))
        return;
    long number = (long)slot->word[0];
    int error = (int)-(int64_t)info.word[0];
    if (!refused(number, error))
        return;
    const struct call *call = NULL;
    for (size_t i = 0; i < sizeof calls / sizeof *calls; i++)
        if (calls[i].number == number)
            call = &calls[i];
    char name[32], unknown[32], what[TEXT], line[2 * TEXT];
    name_of(thread, name, sizeof name);
    snprintf(unknown, sizeof unknown, "syscall %ld", number);
    describe(thread, call, slot->word, what, sizeof what);
    snprintf(line, sizeof line, "%s %s(%s) = %s", name, call ? call->name : unknown, what, strerror(error));
    add(line);
}

static void at_signal(pid_t thread, int number)
{
    char name[32], line[TEXT];
    switch (number) {
    case SIGSEGV: case SIGABRT: case SIGTRAP: case SIGILL: case SIGBUS: case SIGSYS:
        name_of(thread, name, sizeof name);
        snprintf(line, sizeof line, "%s signal %d (%s)", name, number, strsignal(number));
        add(line);
    }
}

static void start(char **argv)
{
    if (ptrace(PTRACE_TRACEME, 0, 0, 0)) {
        perror("PTRACE_TRACEME");
        _exit(126);
    }
    raise(SIGSTOP); /* 等另一邊設好選項 */
    execvp(argv[0], argv);
    perror(argv[0]);
    _exit(127);
}

int main(int argc, char **argv)
{
    int status, result = 1;
    if (argc < 4 || !(report = fopen(argv[2], "w"))) {
        fputs("usage: refused_calls <seconds> <report> <command> [argument...]\n", stderr);
        return 2;
    }
    pid_t child = fork();
    if (child == 0)
        start(argv + 3);
    if (child < 0 || waitpid(child, &status, 0) != child || !WIFSTOPPED(status)) {
        fputs("the command could not be traced\n", stderr);
        return 3;
    }
    long options = PTRACE_O_TRACESYSGOOD | PTRACE_O_TRACEFORK | PTRACE_O_TRACEVFORK |
                   PTRACE_O_TRACECLONE | PTRACE_O_TRACEEXEC | PTRACE_O_EXITKILL;
    if (ptrace(PTRACE_SETOPTIONS, child, 0, (void *)options)) {
        perror("PTRACE_SETOPTIONS");
        kill(child, SIGKILL);
        return 3;
    }
    alarm(atoi(argv[1])); /* 到時自己被 SIGALRM 結束，EXITKILL 讓被追蹤的跟著結束 */
    ptrace(PTRACE_SYSCALL, child, 0, 0);
    for (;;) {
        pid_t thread = waitpid(-1, &status, __WALL);
        if (thread < 0) {
            if (errno == EINTR)
                continue;
            break; /* 全部結束了 */
        }
        if (!WIFSTOPPED(status)) {
            if (WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL)
                add("? killed by signal 9"); /* 被核心殺掉（記憶體不夠）也長這樣 */
            if (thread == child)
                result = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
            continue;
        }
        int number = WSTOPSIG(status), deliver = 0;
        if (number == (SIGTRAP | 0x80)) {
            at_syscall(thread);
        } else if (status >> 16 == 0 && number != SIGSTOP) { /* 不是 fork、exec 的通知，也不是新行程的第一停 */
            at_signal(thread, number);
            deliver = number;
        }
        ptrace(PTRACE_SYSCALL, thread, 0, (void *)(intptr_t)deliver);
    }
    return result;
}
