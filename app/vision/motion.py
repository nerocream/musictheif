"""Short optical-flow tracks in rectified keyboard coordinates. No frame archive."""
import cv2
import numpy as np

from .keyboard import key_x

CENTERS = np.asarray([key_x(p) for p in range(21,109)],dtype=np.float32)


class KeyMotion:
    def __init__(self):
        self.samples = []
        self.reset()

    def reset(self):
        self.prev = None
        self.tracks = np.empty((0,2),np.float32)
        self.age = np.empty(0,np.int16)

    def observe(self,gray,valid):
        row = np.zeros((88,4),np.float16)
        self.samples.append(row)
        if not valid:
            self.reset()
            return
        if self.prev is not None and len(self.tracks):
            self._step(gray,row)
        if len(self.tracks)<42 or len(self.samples)%3==0:
            mask = np.zeros_like(gray)
            mask[33:139,:] = 255
            for x,y in np.rint(self.tracks).astype(int):
                cv2.circle(mask,(x,y),6,0,-1)
            if self.prev is not None:
                moved = cv2.absdiff(gray,self.prev)
                roi = cv2.dilate((moved>7).astype(np.uint8),np.ones((9,9),np.uint8))
                mask *= roi
            if len(self.tracks)<132:
                extra = cv2.goodFeaturesToTrack(gray,132-len(self.tracks),.018,6,mask=mask,blockSize=5)
                if extra is not None:
                    self.tracks = np.vstack([self.tracks,extra.reshape(-1,2)])
                    self.age = np.r_[self.age,np.zeros(len(extra),np.int16)]
        self.prev = gray

    def _step(self,gray,row):
        prev = self.tracks
        opts = dict(winSize=(15,15),maxLevel=2,
                    criteria=(cv2.TERM_CRITERIA_EPS|cv2.TERM_CRITERIA_COUNT,10,.1))
        nxt,status,err = cv2.calcOpticalFlowPyrLK(self.prev,gray,prev,None,**opts)
        step = nxt-prev
        speed = np.linalg.norm(step,axis=1)
        accepted = ((status[:,0]>0)&(err[:,0]<28)&(speed<39)&(nxt[:,0]>1)&(nxt[:,0]<799)
                    &(nxt[:,1]>32)&(nxt[:,1]<141)&(self.age<17))
        # Reject occlusions and vanished features using forward-backward consistency.
        ids = np.where(accepted&(speed>.52))[0]
        if len(ids):
            back,seen,_ = cv2.calcOpticalFlowPyrLK(gray,self.prev,nxt[ids],None,**opts)
            ok = (seen[:,0]>0)&(np.linalg.norm(back-prev[ids],axis=1)<1.45)
            accepted[ids[~ok]] = False
            ids = ids[ok]
        if len(ids):
            x = nxt[ids,0]
            dist = abs(x[:,None]-CENTERS[None,:])
            strength = np.clip((speed[ids]-.45)/4.2,0,1)
            weight = np.maximum(0,1-dist/16)*strength[:,None]*np.minimum(1,(self.age[ids,None]+1)/2)
            total = weight.sum(axis=0)
            row[:,0] = np.minimum(1,total/1.6)
            row[:,1:3] = (weight.T@step[ids])/np.maximum(.001,total[:,None])
            row[:,3] = (weight>.12).sum(axis=0)
        self.tracks = nxt[accepted]
        self.age = self.age[accepted]+1

    def finish(self):
        self.reset()
        data = np.asarray(self.samples)
        self.samples.clear()
        return data
