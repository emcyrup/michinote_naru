"""
送迎・配車（施設設定で「送迎・配車を使う」にした事業所。オウルなど）。

- Vehicle（車両）・Driver（運転手）：事業所ごとに登録する。運転手はログインする職員でなくてよいので別に持つ
- TransportProfile（利用者ごとの送迎の設定）：迎え／送りのある・なし、場所、いつもの車両、注意
- TransportAssignment（その日の配車）：予約 × 迎え／送り ごとに、車両・運転手・時刻・場所・備考。
  配車表は「その日の確定した予約 × 送迎の設定」から作り、この表は決めたぶんだけ持つ。便（グループ）は作らず一覧で見る
"""
from django.db import models

from beneficiaries.models import Beneficiary
from facilities.models import Facility

DIRECTION_PICKUP = 'pickup'
DIRECTION_DROPOFF = 'dropoff'
DIRECTIONS = [(DIRECTION_PICKUP, '迎え'), (DIRECTION_DROPOFF, '送り')]
DIRECTION_LABELS = dict(DIRECTIONS)


class Vehicle(models.Model):
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='vehicles')
    name = models.CharField(max_length=50, verbose_name='車両名', help_text='例：ハイエース（白）・軽ワゴン')
    capacity = models.PositiveSmallIntegerField(default=0, verbose_name='乗れる人数（運転手を除く）',
                                                help_text='0 なら未設定。配車表で人数が超えると色が付きます')
    plate = models.CharField(max_length=30, blank=True, verbose_name='ナンバー・色など')
    default_driver = models.ForeignKey('Driver', on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='default_vehicles', verbose_name='いつもの運転手')
    note = models.CharField(max_length=200, blank=True, verbose_name='備考',
                            help_text='チャイルドシートの数・車いす対応など')
    is_active = models.BooleanField(default=True, verbose_name='使っている')
    order = models.PositiveSmallIntegerField(default=0, verbose_name='並び順')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '車両'
        verbose_name_plural = '車両'
        ordering = ['order', 'pk']

    def __str__(self):
        return self.name


class Driver(models.Model):
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='drivers')
    name = models.CharField(max_length=50, verbose_name='運転手の名前')
    phone = models.CharField(max_length=20, blank=True, verbose_name='電話番号')
    note = models.CharField(max_length=200, blank=True, verbose_name='備考', help_text='出られる曜日・時間など')
    # 運転できる車両（空ならどの車両でも。2026-11-09 オウル：職員ごとに運転できる車種が違う。配車表で運転できない車に入ると赤く出る）
    vehicles = models.ManyToManyField(Vehicle, blank=True, related_name='allowed_drivers', verbose_name='運転できる車両')
    # この運転手としてログインする職員（配車担当）。結びつけると、その人のホームにきょうの送迎が出る
    staff = models.ForeignKey('accounts.StaffAccount', on_delete=models.SET_NULL, null=True, blank=True, related_name='driver_profiles',
                              verbose_name='ログインする職員')
    is_active = models.BooleanField(default=True, verbose_name='在籍中')
    order = models.PositiveSmallIntegerField(default=0, verbose_name='並び順')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '運転手'
        verbose_name_plural = '運転手'
        ordering = ['order', 'pk']

    def __str__(self):
        return self.name

    def can_drive(self, vehicle):
        """その車両を運転できるか（運転できる車両を 1 つも選んでいなければ、どれでも）"""
        if vehicle is None:
            return True
        allowed = getattr(self, '_allowed_ids', None)
        if allowed is None:
            allowed = self._allowed_ids = set(self.vehicles.values_list('pk', flat=True))
        return not allowed or vehicle.pk in allowed


class TransportProfile(models.Model):
    """利用者ごとの送迎の設定（利用者情報の「送迎」欄）"""
    beneficiary = models.OneToOneField(Beneficiary, on_delete=models.CASCADE, related_name='transport', verbose_name='利用者')
    pickup = models.BooleanField(default=False, verbose_name='迎えあり')
    pickup_place = models.CharField(max_length=200, blank=True, verbose_name='迎えの場所', help_text='学校名・自宅など')
    pickup_time = models.TimeField(null=True, blank=True, verbose_name='迎えの目安の時刻')
    dropoff = models.BooleanField(default=False, verbose_name='送りあり')
    dropoff_place = models.CharField(max_length=200, blank=True, verbose_name='送りの場所')
    dropoff_time = models.TimeField(null=True, blank=True, verbose_name='送りの目安の時刻')
    default_vehicle = models.ForeignKey(Vehicle, on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='regulars', verbose_name='いつもの車両')
    note = models.CharField(max_length=200, blank=True, verbose_name='送迎の注意',
                            help_text='チャイルドシート・酔いやすい・引き渡しの相手など')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '送迎の設定'
        verbose_name_plural = '送迎の設定'

    def __str__(self):
        return f'{self.beneficiary} の送迎'

    def has(self, direction):
        return self.pickup if direction == DIRECTION_PICKUP else self.dropoff

    def place(self, direction):
        return self.pickup_place if direction == DIRECTION_PICKUP else self.dropoff_place

    def time(self, direction):
        return self.pickup_time if direction == DIRECTION_PICKUP else self.dropoff_time

    @property
    def summary(self):
        """一覧向けの短い形：「迎え（○○小）・送り（自宅）」。送迎が無ければ空"""
        parts = []
        if self.pickup:
            parts.append('迎え' + (f'（{self.pickup_place}）' if self.pickup_place else ''))
        if self.dropoff:
            parts.append('送り' + (f'（{self.dropoff_place}）' if self.dropoff_place else ''))
        return '・'.join(parts)


class TransportAssignment(models.Model):
    """その日の配車（予約 × 迎え／送り）。設定どおりで変えていない日は行が無くてもよい"""
    reservation = models.ForeignKey('reservations.Reservation', on_delete=models.CASCADE, related_name='transports')
    direction = models.CharField(max_length=10, choices=DIRECTIONS, verbose_name='迎え／送り')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='車両')
    driver = models.ForeignKey(Driver, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='運転手')
    time = models.TimeField(null=True, blank=True, verbose_name='時刻')
    place = models.CharField(max_length=200, blank=True, verbose_name='場所（この日だけ変えるとき）')
    skip = models.BooleanField(default=False, verbose_name='この日は送迎なし')
    added = models.BooleanField(default=False, verbose_name='設定に無いがこの日だけ送迎する')
    note = models.CharField(max_length=200, blank=True, verbose_name='備考')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '配車'
        verbose_name_plural = '配車'
        constraints = [models.UniqueConstraint(fields=['reservation', 'direction'], name='uniq_transport_assignment')]

    def __str__(self):
        return f'{self.reservation} {self.get_direction_display()}'


class GeoPoint(models.Model):
    """住所→座標の控え（2026-11-09）。国土地理院の住所検索などで一度引いた住所は、ここから返す"""
    address = models.CharField(max_length=200, unique=True, verbose_name='住所')
    lat = models.FloatField(verbose_name='緯度')
    lon = models.FloatField(verbose_name='経度')
    source = models.CharField(max_length=20, blank=True, verbose_name='出どころ')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = '住所の座標'
        verbose_name_plural = '住所の座標'

    def __str__(self):
        return self.address


class RouteEstimate(models.Model):
    """
    住所から住所までの車の所要時間の控え（2026-11-09 オウル）。配車表の「所要時間を計算」で一度求めた組は、ここから返す。
    source：google（Distance Matrix）／osrm（国土地理院で座標→OSRM の車の経路）／direct（直線距離からの目安。経路が引けないとき）
    """
    SOURCE_LABELS = {'google': 'Google マップ', 'osrm': '道路の経路（OSRM）', 'direct': '直線距離からの目安'}
    origin = models.CharField(max_length=200, verbose_name='出発の住所')
    destination = models.CharField(max_length=200, verbose_name='到着の住所')
    minutes = models.PositiveSmallIntegerField(verbose_name='所要時間（分）')
    distance_m = models.PositiveIntegerField(default=0, verbose_name='距離（m）')
    source = models.CharField(max_length=20, blank=True, verbose_name='出どころ')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = '所要時間'
        verbose_name_plural = '所要時間'
        unique_together = [('origin', 'destination')]

    def __str__(self):
        return f'{self.origin} → {self.destination}: 約{self.minutes}分'

    @property
    def km(self):
        return round(self.distance_m / 1000, 1)

    @property
    def label(self):
        """「約12分・4.1km」。直線距離からの目安なら「約12分・4.1km（目安）」"""
        s = f'約{self.minutes}分' + (f'・{self.km}km' if self.distance_m else '')
        return s + ('（目安）' if self.source == 'direct' else '')

    @property
    def source_label(self):
        return self.SOURCE_LABELS.get(self.source, self.source)


# =============================================
# 便ごとの配車（2026-11。来所予定で動く事業所＝放課後等デイサービスなど）
#   曜日ごとの送迎パターン（便 = 車両 × 運転手 × 乗る子と時刻）を作り、「この月に適応」でその曜日の日すべてに写す。
#   写したあとは、日ごとの配車（DayRoute）を直す。上の TransportAssignment（予約 × 迎え／送り）とは別の持ち方
# =============================================
class RoutePattern(models.Model):
    """曜日ごとの送迎パターンの便"""
    NAME_MAX = 20

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='route_patterns')
    weekday = models.PositiveSmallIntegerField(verbose_name='曜日（0=月 … 6=日）')
    direction = models.CharField(max_length=10, choices=DIRECTIONS, verbose_name='迎え／送り')
    name = models.CharField(max_length=NAME_MAX, verbose_name='便の名前', help_text='例：1便・学校コース')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='車両')
    driver = models.ForeignKey(Driver, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='運転手')
    depart_time = models.TimeField(null=True, blank=True, verbose_name='出発の時刻')
    attendant = models.CharField(max_length=50, blank=True, verbose_name='添乗員')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = '送迎パターンの便'
        verbose_name_plural = '送迎パターンの便'
        ordering = ['weekday', 'direction', 'order', 'pk']

    def __str__(self):
        return f'{self.get_direction_display()} {self.name}'


class RoutePatternStop(models.Model):
    pattern = models.ForeignKey(RoutePattern, on_delete=models.CASCADE, related_name='stops')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='route_pattern_stops', verbose_name='利用者')
    time = models.TimeField(null=True, blank=True, verbose_name='時刻')
    place = models.CharField(max_length=100, blank=True, verbose_name='場所')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = '送迎パターンの便に乗る子'
        verbose_name_plural = '送迎パターンの便に乗る子'
        ordering = ['order', 'pk']
        constraints = [models.UniqueConstraint(fields=['pattern', 'beneficiary'], name='route_pattern_stop_once')]


class DayRoute(models.Model):
    """その日の便（パターンから写したもの、またはその日だけ足したもの）"""
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='day_routes')
    date = models.DateField(verbose_name='日付')
    direction = models.CharField(max_length=10, choices=DIRECTIONS, verbose_name='迎え／送り')
    name = models.CharField(max_length=RoutePattern.NAME_MAX, verbose_name='便の名前')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='車両')
    driver = models.ForeignKey(Driver, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='運転手')
    depart_time = models.TimeField(null=True, blank=True, verbose_name='出発の時刻')
    attendant = models.CharField(max_length=50, blank=True, verbose_name='添乗員')
    note = models.CharField(max_length=100, blank=True, verbose_name='備考')
    order = models.PositiveSmallIntegerField(default=0)
    pattern = models.ForeignKey(RoutePattern, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name='もとのパターン')
    # 送迎記録（2026-12 成の要望）：実際に出た時刻・戻った時刻と、降りたあとの車内・忘れ物の確認
    actual_depart = models.TimeField(null=True, blank=True, verbose_name='実際に出発した時刻')
    actual_return = models.TimeField(null=True, blank=True, verbose_name='事業所に戻った時刻')
    checked_at = models.DateTimeField(null=True, blank=True, verbose_name='車内・忘れ物を確認した日時')
    checked_by = models.ForeignKey('accounts.StaffAccount', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                   verbose_name='確認した職員')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'その日の便'
        verbose_name_plural = 'その日の便'
        ordering = ['date', 'direction', 'order', 'pk']
        indexes = [models.Index(fields=['facility', 'date'], name='day_route_facility_date')]

    def __str__(self):
        return f'{self.date} {self.get_direction_display()} {self.name}'


class DayRouteStop(models.Model):
    route = models.ForeignKey(DayRoute, on_delete=models.CASCADE, related_name='stops')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='day_route_stops', verbose_name='利用者')
    time = models.TimeField(null=True, blank=True, verbose_name='時刻')
    place = models.CharField(max_length=100, blank=True, verbose_name='場所')
    # いつもの時刻（パターンから写したときの時刻）。その日の時刻がこれと違えば、一覧で色と注釈を付ける
    usual_time = models.TimeField(null=True, blank=True, verbose_name='いつもの時刻')
    actual_time = models.TimeField(null=True, blank=True, verbose_name='実際の時刻（乗った・送り届けた）')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = 'その日の便に乗る子'
        verbose_name_plural = 'その日の便に乗る子'
        ordering = ['order', 'pk']
        constraints = [models.UniqueConstraint(fields=['route', 'beneficiary'], name='day_route_stop_once')]

    @property
    def time_changed(self):
        return bool(self.usual_time and self.time and self.usual_time != self.time)
