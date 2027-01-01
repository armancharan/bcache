// Loopback experiment only. Workers are disposable and exclusively owned
// by this run. A worker error aborts the endpoint, never replay a write.
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

enum { CLIENTS=64, CAP=65536, MAX_KEYS=64, STR=512, BLOCK=32768, MAX_OPS=8192 };
typedef struct { const char *p; int n; } Span;
typedef struct { int n; Span args[2*MAX_KEYS+1]; } Frame;
typedef struct {
    char in[CAP], out[CAP], tx[CAP];
    int used, sent, len, closing, multi, queued, tail, failed;
} Client;
typedef struct { int fd, len, pending; char data[BLOCK]; } Owner;
static Owner owners[4];
static int count, window, pending;
static Client clients[CLIENTS];
static struct pollfd polls[CLIENTS+1];

static int is(Span s, const char *word) {
    return s.n == (int)strlen(word) && !strncasecmp(s.p, word, s.n);
}
static int number(const char *p, int n, int cap) {
    if (!n || n>9 || (n>1 && *p=='0')) return -1;
    int x=0;
    for (int i=0; i<n; i++) {
        if (p[i]<'0' || p[i]>'9') return -1;
        x=x*10+p[i]-'0';
        if (x>cap) return -1;
    }
    return x;
}
// Positive length, incomplete or malformed. Preserve binary bulk arguments.
static int header(const char *p, int n, char tag, int cap, int *v) {
    if (!n) return 0;
    if (p[0]!=tag) return -1;
    for (int j=1; j<n-1 && j<11; j++) {
        if (p[j]=='\r' && p[j+1]=='\n') {
            *v=number(p+1,j-1,cap);
            return *v<0 ? -1 : j+2;
        }
    }
    return n>=12 ? -1 : 0;
}
static int parse(const char *p, int n, Frame *f) {
    int pos=header(p,n,'*',2*MAX_KEYS+1,&f->n);
    if (pos<=0) return pos;
    if (!f->n) return -1;
    for (int i=0; i<f->n; i++) {
        int size;
        int m=header(p+pos,n-pos,'$',STR,&size);
        if (m<=0) return m;
        pos+=m;
        if (n-pos<size+2) return 0;
        f->args[i]=(Span){p+pos,size};
        pos+=size;
        if (p[pos]!='\r' || p[pos+1]!='\n') return -1;
        pos+=2;
    }
    return pos;
}
static Owner *owner(Span k) {
    uint32_t h=2166136261u;
    for (int i=0; i<k.n; i++) h=(h^(unsigned char)k.p[i])*16777619u;
    return owners+((h^(h>>16)) % count);
}
static void send_all(int fd,const char *p,int n) {
    while (n) {
        int m=send(fd,p,n,MSG_NOSIGNAL);
        if (m<=0) exit(2);
        p+=m;
        n-=m;
    }
}
static void receive(int fd,char *p,int n) {
    while (n) {
        int m=recv(fd,p,n,0);
        if (m<=0) exit(2);
        p+=m;
        n-=m;
    }
}
static void flush(Owner *o) {
    if (o->len) send_all(o->fd,o->data,o->len);
    o->len=0;
}
// Commands for one key always use one ordered stream. Reads and external
// replies cannot pass this barrier. A bounded window limits unread replies.
static void commit(void) {
    if (!pending) return;
    for (int j=0;j<count;j++) flush(&owners[j]);
    for (int j=0;j<count;j++) {
        Owner *o=&owners[j];
        char ok[MAX_OPS*5];
        receive(o->fd,ok,5*o->pending);
        for (int i=0;i<o->pending;i++) if (memcmp(ok+5*i,"+OK\r\n",5)) exit(2);
        o->pending=0;
    }
    pending=0;
}
static void stage(Span k,const char *p,int n) {
    if (pending==MAX_OPS) commit();
    Owner *o=owner(k);
    if (n>BLOCK) exit(2);
    if (o->len+n>BLOCK) flush(o);
    memcpy(o->data+o->len,p,n);
    o->len+=n;
    o->pending++;
    pending++;
}
static int bulk(char *p,Span x) {
    int n=sprintf(p,"$%d\r\n",x.n);
    memcpy(p+n,x.p,x.n);
    memcpy(p+n+x.n,"\r\n",2);
    return n+x.n+2;
}
static void put(Span k,Span v) {
    char wire[2*STR+64]="*3\r\n$3\r\nSET\r\n";
    int n=13;
    n+=bulk(wire+n,k);
    n+=bulk(wire+n,v);
    stage(k,wire,n);
}
typedef struct { int n; char v[STR+16]; } Value;
static void get(Span k,Value *v) {
    int fd=owner(k)->fd;
    char wire[STR+64]="*2\r\n$3\r\nGET\r\n";
    int n=13+bulk(wire+13,k);
    send_all(fd,wire,n);
    receive(fd,v->v,5);
    if (!memcmp(v->v,"$-1\r\n",5)) { v->n=5; return; }
    int size,head=header(v->v,5,'$',STR,&size);
    if (!head) { receive(fd,v->v+5,1); head=header(v->v,6,'$',STR,&size); }
    if (head<=0) exit(2);
    v->n=head+size+2;
    int got=head>5 ? head : 5;
    receive(fd,v->v+got,v->n-got);
    if (memcmp(v->v+v->n-2,"\r\n",2)) exit(2);
}
// With no writers between scans, keys can only disappear by expiry.
// Consecutive equal scans agree at the boundary between the scans.
static void snapshot(Span *keys,int n,Value *values) {
    commit();
    for (int i=0;i<n;i++) get(keys[i],values+i);
    if (n<2) return;
    for (int pass=0;pass<=n;pass++) {
        int changed=0;
        for (int i=0;i<n;i++) {
            Value v;
            get(keys[i],&v);
            if (v.n!=values[i].n || memcmp(v.v,values[i].v,v.n)) {
                values[i]=v;
                changed=1;
            }
        }
        if (!changed) return;
    }
    exit(2);
}
static void reply(Client *c,const char *p,int n) {
    if (n>CAP-c->len) exit(2);
    memcpy(c->out+c->len,p,n);
    c->len+=n;
}
static void say(Client *c,const char *s) { reply(c,s,strlen(s)); }
static void array(Client *c,int n) {
    char a[32];
    int len=sprintf(a,"*%d\r\n",n);
    reply(c,a,len);
}
static void reset_tx(Client *c) {
    c->multi=c->queued=c->tail=c->failed=0;
}
// Bounded MULTI of plain GET and SET. Read the pre-state once and overlay
// earlier writes in queue order. Nothing else runs during this operation.
static void execute(Client *c) {
    if (c->failed) { say(c,"-EXECABORT Transaction discarded because of previous errors.\r\n"); return; }
    Span keys[MAX_KEYS], values[MAX_KEYS];
    Value old[MAX_KEYS];
    int pos=0;
    for (int i=0;i<c->queued;i++) {
        Frame f;
        int n=parse(c->tx+pos,c->tail-pos,&f);
        if (n<=0) exit(2);
        pos+=n;
        keys[i]=f.args[1];
        values[i]=f.n==3 ? f.args[2] : (Span){0};
    }
    snapshot(keys,c->queued,old);
    array(c,c->queued);
    for (int i=0;i<c->queued;i++) {
        if (values[i].p) {
            put(keys[i],values[i]);
            say(c,"+OK\r\n");
            for (int j=i+1;j<c->queued;j++)
                if (keys[i].n==keys[j].n && !memcmp(keys[i].p,keys[j].p,keys[i].n))
                    old[j].n=bulk(old[j].v,values[i]);
        } else reply(c,old[i].v,old[i].n);
    }
    commit();
}
static int writable(Frame *f) {
    Span *a=f->args;
    return is(a[0],"SET") && (f->n==3 || (f->n==5 &&
        (is(a[3],"EX") || is(a[3],"PX")) && number(a[4].p,a[4].n,999999999)>0));
}
// The first frame is fully parsed. Match every byte outside the binary
// key and value, including any expiry arguments, before consuming more.
static int run_sets(Client *c,Frame *f,const char *p,int n,int available) {
    Span key=f->args[1], value=f->args[2];
    int front=key.p-p, middle=front+key.n, data=value.p-p, tail=data+value.n;
    int pos=0;
    do {
        stage((Span){p+pos+front,key.n},p+pos,n);
        say(c,"+OK\r\n");
        pos+=n;
    } while (available-pos>=n && CAP-c->len>=5 &&
             !memcmp(p+pos,p,front) &&
             !memcmp(p+pos+middle,p+middle,data-middle) &&
             !memcmp(p+pos+tail,p+tail,n-tail));
    return pos;
}
static void command(Client *c,Frame *f,const char *wire,int n) {
    Span *a=f->args;
    int argc=f->n, set=is(a[0],"SET"), read=is(a[0],"GET") && argc==2;
    if (c->multi) {
        if (argc==1 && is(a[0],"EXEC")) { execute(c); reset_tx(c); return; }
        if (argc==1 && is(a[0],"DISCARD")) { reset_tx(c); say(c,"+OK\r\n"); return; }
        if (((set && argc==3) || read) && c->queued<MAX_KEYS && n<=CAP-c->tail) {
            memcpy(c->tx+c->tail,wire,n);
            c->tail+=n;
            c->queued++;
            say(c,"+QUEUED\r\n");
            return;
        }
        c->failed=1;
    } else if (read) {
        Value v;
        snapshot(a+1,1,&v);
        reply(c,v.v,v.n);
        return;
    } else if (is(a[0],"MSET") && argc>=3 && argc%2) {
        for (int i=1;i<argc;i+=2) put(a[i],a[i+1]);
        say(c,"+OK\r\n");
        return;
    } else if (is(a[0],"MGET") && argc>=2 && argc<=MAX_KEYS+1) {
        Value v[MAX_KEYS];
        snapshot(a+1,argc-1,v);
        array(c,argc-1);
        for (int i=0;i<argc-1;i++) reply(c,v[i].v,v[i].n);
        return;
    } else if (argc==1 && is(a[0],"MULTI")) {
        c->multi=1;
        say(c,"+OK\r\n");
        return;
    } else if (argc==1 && is(a[0],"PING")) { say(c,"+PONG\r\n"); return; }
    say(c,"-ERR unsupported operation in benchmark\r\n");
}

// One bounded turn per ready client. A blocked reader retains at most
// one turn of output. Never wait on client sockets while holding a turn.
static int consume(Client *c) {
    int pos=0;
    while (pos<c->used) {
        Frame f;
        int n=parse(c->in+pos,c->used-pos,&f);
        if (!n) {
            if (c->used-pos==CAP) c->closing=1;
            break;
        }
        if (n<0) { c->closing=1; break; }
        int need=(is(f.args[0],"MGET") || is(f.args[0],"EXEC")) ?
                 MAX_KEYS*(STR+16)+32 : STR+128;
        if (CAP-c->len<need) break;
        if (!c->multi && writable(&f)) pos+=run_sets(c,&f,c->in+pos,n,c->used-pos);
        else {
            command(c,&f,c->in+pos,n);
            pos+=n;
        }
    }
    if (pos) {
        c->used-=pos;
        memmove(c->in,c->in+pos,c->used);
    }
    return pos;
}
static void drop(int i) {
    close(polls[i].fd);
    polls[i].fd=-1;
    Client *c=&clients[i-1];
    c->used=c->sent=c->len=c->closing=0;
    reset_tx(c);
}
static void deliver(int i) {
    Client *c=&clients[i-1];
    struct pollfd *p=polls+i;
    if (c->len>c->sent) {
        int n=send(p->fd,c->out+c->sent,c->len-c->sent,MSG_NOSIGNAL|MSG_DONTWAIT);
        if (n<0 && (errno==EAGAIN || errno==EINTR)) { p->events=POLLOUT; return; }
        if (n<=0) { drop(i); return; }
        c->sent+=n;
        if (c->sent<c->len) { p->events=POLLOUT; return; }
    }
    c->len=c->sent=0;
    if (c->closing) drop(i);
    else p->events=POLLIN;
}
static int publish(int *ready,int n) {
    int buffered=0;
    commit();
    for (int j=0;j<n;j++) {
        int k=ready[j];
        deliver(k);
        if (polls[k].events==POLLIN && clients[k-1].used) buffered=1;
    }
    return buffered;
}
int main(int argc,char **argv) {
    // Inherited loopback listener, clients per barrier, connected worker fds.
    if (argc<4 || argc>7) return 1;
    count=argc-3;
    window=atoi(argv[2]);
    if (window<1 || window>CLIENTS) return 1;
    polls[0]=(struct pollfd){.fd=atoi(argv[1]),.events=POLLIN};
    for (int i=1;i<=CLIENTS;i++) polls[i].fd=-1;
    for (int i=0;i<count;i++) {
        int fd=owners[i].fd=atoi(argv[3+i]), one=1;
        struct timeval t={.tv_sec=5};
        if (setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&t,sizeof(t)) ||
            setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&t,sizeof(t)) ||
            setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof(one))) return 1;
    }
    int ready[CLIENTS], buffered=0;
    for (;;) {
        int rc=poll(polls,CLIENTS+1,buffered ? 0 : -1);
        if (rc<0 && errno==EINTR) continue;
        if (rc<0) return 1;
        int nready=0;
        buffered=0;
        for (int i=1;i<=CLIENTS;i++) {
            struct pollfd *p=polls+i;
            if (p->fd<0) continue;
            Client *c=&clients[i-1];
            if (p->events==POLLOUT) {
                if (p->revents) deliver(i);
                if (p->fd>=0 && p->events==POLLIN && c->used) buffered=1;
                continue;
            }
            int eof=0;
            if (p->revents && c->used<CAP) {
                int r=recv(p->fd,c->in+c->used,CAP-c->used,MSG_DONTWAIT);
                if (r>0) c->used+=r;
                else if (!r || (errno!=EAGAIN && errno!=EINTR)) eof=1;
            }
            if (!c->used && !eof) continue;
            int consumed=consume(c);
            if (eof && (!consumed || !c->used)) c->closing=1;
            if (!consumed && !c->closing) continue;
            ready[nready++]=i;
            if (nready==window) {
                buffered|=publish(ready,nready);
                nready=0;
            }
        }
        buffered|=publish(ready,nready);
        if (polls[0].revents&POLLIN) {
            int fd=accept(polls[0].fd,NULL,NULL);
            if (fd<0) continue;
            int one=1;
            setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof(one));
            int i=1;
            while (i<=CLIENTS && polls[i].fd>=0) i++;
            if (i<=CLIENTS) polls[i]=(struct pollfd){.fd=fd,.events=POLLIN};
            else close(fd);
        }
    }
}
