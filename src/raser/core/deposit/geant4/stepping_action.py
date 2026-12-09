from raser.core.deposit.geant4.g4ppyy_runtime import g4b

g4b.include("G4UserSteppingAction.hh")

class GeneralSteppingAction(g4b.G4UserSteppingAction):
    "My Stepping Action"
    def __init__(self, eventAction, observers=None):
        super().__init__()
        self.fEventAction = eventAction
        # observers: the entry points of experiment scripts; those with a
        # step method see the steps taken in the volumes they watch
        self.observers = [
            observer for observer in (observers or []) if hasattr(observer, "step")
        ]

    def UserSteppingAction(self, step):
        edep = step.GetTotalEnergyDeposit()
        point_pre  = step.GetPreStepPoint()
        point_post = step.GetPostStepPoint()
        point_in   = point_pre.GetPosition()
        point_out  = point_post.GetPosition()
        volume = point_pre.GetTouchable().GetVolume().GetLogicalVolume()
        self.volume_name = str(volume.GetName())

        # a step belongs to the slot its front point lies in
        if self.volume_name in self.fEventAction.slots: # important, no if => no signal
            self.fEventAction.RecordDevice(
                self.volume_name, edep, point_in, point_out, point_pre.GetGlobalTime()
            )
        # the observers watch slots and objects alike; an inner shell
        # <object>.shell<k> of an ellipsoid object belongs to that object. The
        # step is given at its middle [um] in the world, and at the global time
        # of its start [s]
        owner, mark, index = self.volume_name.rpartition(".shell")
        if not (mark and index.isdigit()):
            owner = self.volume_name
        for observer in self.observers:
            if self.volume_name in observer.watched:
                name = self.volume_name
            elif owner in observer.watched:
                name = owner
            else:
                continue
            observer.step(
                self.fEventAction.event_number,
                name,
                edep,
                (point_in.getX() + point_out.getX()) * 500,
                (point_in.getY() + point_out.getY()) * 500,
                (point_in.getZ() + point_out.getZ()) * 500,
                point_pre.GetGlobalTime() / g4b.s,
            )
